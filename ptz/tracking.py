"""
Rastreio automático de pessoas.

Fluxo:  vídeo RTSP  ->  detector (YOLOX)  ->  associação ao alvo travado  ->
        controle de pan/tilt/zoom em malha fechada (25 Hz).

Pontos que fazem diferença em relação ao rastreio embutido da câmera:
- trava numa pessoa (posição + cor da roupa), não pula para quem passa na frente;
- compensa o atraso do vídeo usando o histórico de posição da câmera
  (é isso que evita a câmera "ir e voltar");
- zona morta com histerese: pequenos balanços não movem a câmera;
- antecipa o movimento de quem está andando (feed-forward de velocidade);
- aceleração limitada: arranca e para suave;
- enquadramento por regra (altura da cabeça) e zoom automático opcional.
"""
import collections
import json
import math
import os
import threading
import time
from dataclasses import dataclass, asdict

import numpy as np

try:
    import cv2
except Exception:  # noqa
    cv2 = None

from .calibration import SpeedMapper
from .motion import STALE_S


# ---------------------------------------------------------------------- campo de visão
class FovModel:
    """Quantas unidades de pan/tilt cabem na largura/altura do quadro, por posição de zoom."""

    def __init__(self, table=None, calibrated=False, latency=None):
        # zoom -> (unid. pan por largura do quadro, unid. tilt por altura do quadro)
        self.table = table or {0: (1000.0, 560.0), 16384: (50.0, 28.0)}
        self.calibrated = calibrated
        self.latency = latency          # atraso medido do vídeo (s)

    def at(self, zoom):
        keys = sorted(self.table)
        if zoom <= keys[0]:
            return self.table[keys[0]]
        if zoom >= keys[-1]:
            return self.table[keys[-1]]
        for a, b in zip(keys, keys[1:]):
            if a <= zoom <= b:
                f = (zoom - a) / (b - a)
                pa, ta = self.table[a]
                pb, tb = self.table[b]
                # interpolação logarítmica (o campo de visão encolhe de forma ~exponencial)
                return (math.exp(math.log(pa) + f * (math.log(pb) - math.log(pa))),
                        math.exp(math.log(ta) + f * (math.log(tb) - math.log(ta))))
        return self.table[keys[-1]]

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"calibrated": self.calibrated, "latency": self.latency,
                       "table": {str(k): v for k, v in self.table.items()}}, f, indent=2)

    @staticmethod
    def load(path):
        if not os.path.exists(path):
            return FovModel()
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return FovModel({int(k): tuple(v) for k, v in d["table"].items()}, d.get("calibrated", False),
                        d.get("latency"))


def _gray(frame):
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return np.float32(g)


def _wait_frame(video, after_ts, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        f, ts = video.latest()
        if f is not None and ts > after_ts:
            return f, ts
        time.sleep(0.02)
    return video.latest()


def measure_latency(cam, video, trials=3, stop_event=None, log=print):
    """Mede o atraso do vídeo: instante em que a câmera começa a se mover (VISCA)
    vs. instante em que a imagem começa a se deslocar."""
    results = []
    st0 = cam.get_state()
    p0, t0, z0 = st0.pan, st0.tilt, st0.zoom
    win = None
    direction = 1
    for _ in range(trials):
        if stop_event is not None and stop_event.is_set():
            break
        cam.goto_and_wait(p0, t0, None, timeout=8, stop_event=stop_event)
        time.sleep(1.5)
        ref, ref_ts = _wait_frame(video, time.monotonic())
        if ref is None:
            break
        g_ref = _gray(ref)
        if win is None:
            win = cv2.createHanningWindow(g_ref.shape[::-1], cv2.CV_32F)
        t_cmd = time.monotonic()
        cam.drive(direction, 0, 8, 1, force=True)
        t_img = None
        last_ts = ref_ts
        while time.monotonic() - t_cmd < 2.5:
            f, ts = _wait_frame(video, last_ts, 0.5)
            if f is None or ts == last_ts:
                continue
            last_ts = ts
            (sx, sy), resp = cv2.phaseCorrelate(g_ref, _gray(f), win)
            if abs(sx) >= 3 and resp > 0.08:
                t_img = ts
                break
        cam.stop_all()
        hist = [h for h in list(cam.history) if h.ts >= t_cmd - 0.1]
        t_pos = next((h.ts for h in hist if abs(h.pan - p0) >= 2), None)
        if t_img and t_pos:
            lat = t_img - t_pos
            if 0.0 < lat < 3.0:
                results.append(lat)
                log(f"  atraso do vídeo: {lat * 1000:.0f} ms")
        direction = -direction
    cam.goto_and_wait(p0, t0, None, timeout=8)
    if not results:
        return None
    results.sort()
    return results[len(results) // 2]


def _wait_zoom_stable(cam, timeout=30.0, stop_event=None):
    end = time.monotonic() + timeout
    last, stable_since = None, time.monotonic()
    while time.monotonic() < end:
        if stop_event is not None and stop_event.is_set():
            break
        z = cam.get_state().zoom
        if z != last:
            last, stable_since = z, time.monotonic()
        elif time.monotonic() - stable_since > 1.2:
            break
        time.sleep(0.1)
    return cam.get_state().zoom


def calibrate_fov(cam, video, progress=None, stop_event=None, log=print):
    """Mede o campo de visão em vários níveis de zoom movendo a câmera um pouco e
    medindo o deslocamento da imagem (correlação de fase). Precisa de uma cena
    parada com alguma textura (o palco vazio é ideal). ~1 minuto."""
    st0 = cam.get_state()
    p0, t0 = st0.pan, st0.tilt
    # 1) atraso do vídeo (no zoom aberto)
    if progress:
        progress(0.0, "Medindo o atraso do vídeo…")
    cam.goto_and_wait(p0, t0, 0, timeout=30, stop_event=stop_event)
    _wait_zoom_stable(cam, 30, stop_event)
    latency = measure_latency(cam, video, stop_event=stop_event, log=log)
    if latency is not None:
        log(f"  atraso do vídeo considerado: {latency * 1000:.0f} ms")
    # 2) descobre o zoom máximo (espera o zoom parar de verdade)
    if progress:
        progress(0.05, "Indo ao zoom máximo…")
    cam.zoom(1, 7, force=True)          # zoom até o fim do curso (tele)
    time.sleep(1.0)
    zmax = _wait_zoom_stable(cam, 40, stop_event)
    cam.zoom(0, 0, force=True)
    zmax = max(zmax, 1000)
    log(f"  zoom máximo da câmera: {zmax}")
    levels = [0, 0.15, 0.3, 0.45, 0.6, 0.75, 0.9]
    table = {}
    guess_pan, guess_tilt = 1000.0, 560.0
    win = None
    for i, frac in enumerate(levels):
        if stop_event is not None and stop_event.is_set():
            return None
        z = int(zmax * frac)
        if progress:
            progress(i / len(levels), f"Campo de visão: zoom {int(frac * 100)}%")
        cam.goto_and_wait(p0, t0, z, timeout=30, stop_event=stop_event)
        _wait_zoom_stable(cam, 30, stop_event)
        time.sleep(0.8)
        res = {}
        for axis in ("pan", "tilt"):
            guess = guess_pan if axis == "pan" else guess_tilt
            delta = max(2, int(guess * 0.12))
            for attempt in range(3):
                cam.goto_and_wait(p0, t0, z, timeout=8, stop_event=stop_event)
                time.sleep(0.7)
                fa, tsa = _wait_frame(video, time.monotonic())
                fa, tsa = _wait_frame(video, tsa)
                if axis == "pan":
                    cam.goto_and_wait(p0 + delta, t0, z, timeout=8, stop_event=stop_event)
                else:
                    cam.goto_and_wait(p0, t0 + delta, z, timeout=8, stop_event=stop_event)
                time.sleep(0.7)
                fb, tsb = _wait_frame(video, time.monotonic())
                fb, tsb = _wait_frame(video, tsb)
                if fa is None or fb is None:
                    log("  sem vídeo para medir o campo de visão")
                    return None
                ga, gb = _gray(fa), _gray(fb)
                if win is None or win.shape != ga.shape:
                    win = cv2.createHanningWindow(ga.shape[::-1], cv2.CV_32F)
                (sx, sy), resp = cv2.phaseCorrelate(ga, gb, win)
                h, w = ga.shape
                shift = abs(sx) / w if axis == "pan" else abs(sy) / h
                if resp < 0.05 or shift < 0.02:
                    delta = int(delta * 2.5) + 1
                    continue
                if shift > 0.35:
                    delta = max(1, int(delta / 2.5))
                    continue
                res[axis] = delta / shift
                break
        if "pan" in res:
            guess_pan = res["pan"]
            guess_tilt = res.get("tilt", guess_pan * 9 / 16)
            table[z] = (res["pan"], res.get("tilt", res["pan"] * 9 / 16))
            log(f"  zoom {z}: largura do quadro = {table[z][0]:.0f} unid. de pan, altura = {table[z][1]:.0f} unid. de tilt")
        else:
            log(f"  zoom {z}: não foi possível medir (cena sem textura?)")
    cam.goto_and_wait(p0, t0, st0.zoom, timeout=30)
    if len(table) < 2:
        return None
    # completa o zoom máximo por extrapolação
    keys = sorted(table)
    if keys[-1] < zmax and len(keys) >= 2:
        a, b = keys[-2], keys[-1]
        k = (math.log(table[b][0]) - math.log(table[a][0])) / (b - a)
        f = math.exp(k * (zmax - b))
        table[zmax] = (table[b][0] * f, table[b][1] * f)
    if progress:
        progress(1.0, "Campo de visão calibrado")
    return FovModel(table, True, latency)


# ---------------------------------------------------------------------- enquadramentos
@dataclass
class Framing:
    head_y: float      # altura desejada do topo da cabeça (fração do quadro, de cima)
    width: float       # largura desejada da pessoa (fração do quadro) p/ zoom automático
    full_height: float = 0.0   # >0: corpo inteiro, altura desejada da pessoa


FRAMINGS = {
    "Corpo inteiro": Framing(0.15, 0.10, full_height=0.68),
    "Americano (joelhos)": Framing(0.13, 0.17),
    "Meio corpo": Framing(0.12, 0.27),
    "Close": Framing(0.12, 0.42),
}


@dataclass
class TrackSettings:
    framing: str = "Americano (joelhos)"
    auto_zoom: bool = False
    deadzone_x: float = 0.08      # fração do quadro (meia-largura da zona morta)
    deadzone_y: float = 0.10
    gain: float = 1.6             # 1/s: quão rápido corrige o erro
    feedforward: float = 0.5      # quanto da velocidade de quem anda é antecipado
    feedforward_max: float = 0.9  # ... quando a pessoa anda firme numa direção (antecipação adaptativa)
    accel: float = 0.6            # quadros/s²: limite de aceleração (arranque/parada suaves)
    brake_ratio: float = 1.8      # frenagem até 1,8x mais forte que o arranque (para não passar do ponto)
    max_speed: float = 0.7        # quadros/s: limite de velocidade
    video_latency: float = 0.5    # s: atraso do vídeo RTSP (medido na calibração)
    lost_timeout: float = 1.2     # s sem ver o alvo -> para
    exit_follow_s: float = 2.0    # s indo atrás de quem saiu pela lateral do quadro
    min_conf: float = 0.40


# ---------------------------------------------------------------------- aparência e pistas
def _hist_region(frame, box, fy1, fy2):
    x1, y1, x2, y2 = [int(v) for v in box[:4]]
    h, w = y2 - y1, x2 - x1
    rx1, rx2 = x1 + int(w * 0.22), x2 - int(w * 0.22)
    ry1, ry2 = y1 + int(h * fy1), y1 + int(h * fy2)
    H, W = frame.shape[:2]
    roi = frame[max(0, ry1):min(H, max(ry1 + 2, ry2)), max(0, rx1):min(W, max(rx1 + 2, rx2))]
    if roi.size < 12:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # matiz x saturação + um canal de brilho (roupa preta/branca/cinza tem pouca matiz)
    hs = cv2.calcHist([hsv], [0, 1], None, [16, 6], [0, 180, 0, 256]).flatten()
    v = cv2.calcHist([hsv], [2], None, [8], [0, 256]).flatten()
    vec = np.concatenate([hs / max(hs.sum(), 1e-6), 0.6 * v / max(v.sum(), 1e-6)]).astype(np.float32)
    return vec / vec.sum()


def _appearance(frame, box):
    """Assinatura da roupa: parte de cima (tronco) e parte de baixo (pernas), separadas."""
    up = _hist_region(frame, box, 0.18, 0.52)
    lo = _hist_region(frame, box, 0.55, 0.90)
    if up is None:
        return None
    return (up, lo)


def _hdist(a, b):
    if a is None or b is None:
        return None
    return float(cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))   # 0 = igual, 1 = diferente


def _app_dist(a, b):
    """Distância entre duas assinaturas (0 = mesma roupa, 1 = totalmente diferente)."""
    if a is None or b is None:
        return 0.5
    du = _hdist(a[0], b[0])
    dl = _hdist(a[1], b[1])
    if dl is None:
        return du
    return 0.6 * du + 0.4 * dl


def _app_blend(old, new, a):
    if old is None:
        return new
    if new is None:
        return old
    up = cv2.addWeighted(old[0], 1 - a, new[0], a, 0)
    lo = new[1] if old[1] is None else (old[1] if new[1] is None else cv2.addWeighted(old[1], 1 - a, new[1], a, 0))
    return (up, lo)


def _median(vals):
    v = sorted(vals)
    n = len(v)
    if n == 0:
        return 0.0
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _percentile(vals, q):
    v = sorted(vals)
    if not v:
        return 0.0
    i = q * (len(v) - 1)
    lo = int(i)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (i - lo)


def _iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


class PersonTrack:
    """Uma pessoa acompanhada ao longo do tempo, em coordenadas do palco
    (unidades de pan/tilt), que não mudam quando a câmera se move."""
    _next = 1

    def __init__(self, world, norm, app, ts):
        self.id = PersonTrack._next
        PersonTrack._next += 1
        self.cx, self.top, self.w, self.h = world
        self.vx = 0.0
        self.norm = norm              # última caixa no quadro (0..1)
        self.app = app
        self.hits = 1
        self.last_ts = ts             # instante do último quadro em que foi vista
        self.first_ts = ts

    def predict_cx(self, ts):
        dt = max(0.0, min(1.0, ts - self.last_ts))
        return self.cx + self.vx * dt

    def update(self, world, norm, app, ts, isolated):
        dt = ts - self.last_ts
        cx, top, w, h = world
        if 0 < dt < 1.0:
            v = (cx - self.cx) / dt
            vmax = 2.5 * max(self.w, w)               # ~2,5 larguras de pessoa por segundo
            v = max(-vmax, min(vmax, v))
            self.vx = 0.6 * self.vx + 0.4 * v
        self.cx, self.top = cx, top
        self.w = 0.7 * self.w + 0.3 * w
        self.h = 0.7 * self.h + 0.3 * h
        self.norm = norm
        if isolated and app is not None:              # só aprende a roupa quando não há ninguém encostado
            self.app = _app_blend(self.app, app, 0.15)
        self.hits += 1
        self.last_ts = ts

    @property
    def confirmed(self):
        return self.hits >= 3


class Tracker:
    def __init__(self, cam, video, detector, calibration, fov: FovModel, settings: TrackSettings = None, log=print):
        self.cam = cam
        self.video = video
        self.detector = detector
        self.cal = calibration
        self.fov = fov
        self.s = settings or TrackSettings()
        self.log = log
        self.running = False
        self.following = False
        self.detections = []          # [(x1,y1,x2,y2,score)] normalizados 0..1
        self.det_ts = 0.0
        self.target = None            # caixa normalizada do alvo
        self.tracks = []              # PersonTrack de todas as pessoas na cena
        self.target_id = None
        self.target_ref = None        # roupa de referência guardada ao travar
        self.covisible = set()        # pistas vistas junto com o alvo (não podem ser ele)
        self.target_seen = 0.0
        self.target_frame_ts = 0.0
        self.target_world = None      # (pan, tilt) estimado do alvo
        self.target_vel = (0.0, 0.0)  # unid/s
        self.lock_point = None        # clique do usuário aguardando detecção
        self.status = "parado"
        self.det_fps = 0.0
        self._v = [0.0, 0.0]
        self._moving = [False, False]
        self._zooming = 0
        self._zoom_speed = 1
        self._ff = self.s.feedforward
        self._exiting = False
        self._obs = collections.deque()
        self._obs_tid = None
        self._vy_since = None
        self._zoom_changed_ts = 0.0
        self._last_zoom_pos = 0
        self._zoom_in_block = 0.0
        self._cut_since = None
        self._lock = threading.Lock()
        self.log_path = None
        self._logf = None

    # ---------------------------------------------------------------- controle externo
    def start(self):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._detect_loop, daemon=True).start()
        threading.Thread(target=self._control_loop, daemon=True).start()

    def stop(self):
        self.running = False
        self.following = False

    def set_following(self, on: bool):
        self.following = on
        self._v = [0.0, 0.0]
        self._moving = [False, False]
        if not on:
            self.status = "pausado"
            try:
                self.cam.stop_all()
            except Exception:
                pass

    def lock_at(self, x, y):
        """Trava na pessoa sob o ponto (x, y normalizados)."""
        with self._lock:
            best = None
            for t in self.tracks:
                if self.det_ts - t.last_ts > 0.3:
                    continue
                b = t.norm
                if b[0] <= x <= b[2] and b[1] <= y <= b[3]:
                    area = (b[2] - b[0]) * (b[3] - b[1])
                    if best is None or area < best[0]:
                        best = (area, t)
            if best:
                self._lock_track(best[1])
                return True
            self.lock_point = (x, y, time.monotonic())
            return False

    def release_target(self):
        with self._lock:
            self.target_id = None
            self.target = None
            self.target_ref = None
            self.target_world = None
            self.covisible = set()

    def _lock_track(self, t):
        self.target_id = t.id
        self.target_ref = t.app
        self.covisible = set()
        self.target = t.norm
        self.target_seen = time.monotonic()
        self.target_frame_ts = t.last_ts
        self.target_world = None
        self.target_vel = (0.0, 0.0)
        self.log(f"Alvo travado: pessoa #{t.id}.")

    # ---------------------------------------------------------------- detecção
    def _detect_loop(self):
        last_ts = 0.0
        n, t0 = 0, time.monotonic()
        while self.running:
            frame, ts = self.video.latest()
            if frame is None or ts == last_ts:
                time.sleep(0.005)
                continue
            last_ts = ts
            try:
                dets = self.detector.detect(frame)
            except Exception as e:  # noqa
                self.status = f"erro no detector: {e}"
                time.sleep(0.5)
                continue
            h, w = frame.shape[:2]
            dets = [d for d in dets if d[4] >= self.s.min_conf]
            norm = [(d[0] / w, d[1] / h, d[2] / w, d[3] / h, d[4]) for d in dets]
            with self._lock:
                self.detections = norm
                self.det_ts = ts
                try:
                    self._associate(frame, dets, norm, ts)
                except Exception as e:  # noqa
                    self.status = f"erro no rastreador: {e}"
            n += 1
            if n >= 10:
                now = time.monotonic()
                self.det_fps = n / (now - t0)
                n, t0 = 0, now

    def _associate(self, frame, dets_px, norm, ts):
        st = self.cam.state_at(ts - self.s.video_latency)
        fpw, fth = self.fov.at(st.zoom)
        # 1) detecções em coordenadas do palco
        obs = []
        for d, dp in zip(norm, dets_px):
            world = (st.pan + ((d[0] + d[2]) / 2 - 0.5) * fpw,
                     st.tilt - (d[1] - 0.5) * fth,
                     max(1e-3, (d[2] - d[0]) * fpw),
                     max(1e-3, (d[3] - d[1]) * fth))
            obs.append((world, d, _appearance(frame, dp)))
        isolated = []
        for i, (_, d, _) in enumerate(obs):
            iso = True
            for j, (_, e, _) in enumerate(obs):
                if i != j and min(d[2], e[2]) - max(d[0], e[0]) > -0.01 and _iou(d, e) > 0.02:
                    iso = False
                    break
            isolated.append(iso)

        # 2) associação pista <-> detecção (menor custo primeiro)
        pairs = []
        for ti, t in enumerate(self.tracks):
            age = ts - t.last_ts
            pcx = t.predict_cx(ts)
            for oi, (wd, d, app) in enumerate(obs):
                cx, top, w, h = wd
                dn = abs(cx - pcx) / max(t.w, w)
                dtop = abs(top - t.top) / max(t.h, h)
                size = abs(math.log(w / t.w))
                if dn > 1.0 + 0.8 * min(age, 1.5) or size > 0.8:
                    continue
                ad = _app_dist(t.app, app)
                if ad > 0.65 and dn > 0.3:
                    continue
                pairs.append((dn + 0.5 * dtop + 0.3 * size + 1.2 * ad, ti, oi))
        pairs.sort()
        used_t, used_o, matched = set(), set(), {}
        for _, ti, oi in pairs:
            if ti in used_t or oi in used_o:
                continue
            used_t.add(ti)
            used_o.add(oi)
            matched[oi] = self.tracks[ti]
            wd, d, app = obs[oi]
            self.tracks[ti].update(wd, d, app, ts, isolated[oi])
        for oi, (wd, d, app) in enumerate(obs):
            if oi not in used_o:
                t = PersonTrack(wd, d, app, ts)
                self.tracks.append(t)
                matched[oi] = t
        self.tracks = [t for t in self.tracks if ts - t.last_ts < 4.0]
        visible = [t for t in self.tracks if t.last_ts == ts]

        # 3) clique pendente
        if self.lock_point and time.monotonic() - self.lock_point[2] < 2.0:
            x, y, _ = self.lock_point
            for t in visible:
                b = t.norm
                if b[0] <= x <= b[2] and b[1] <= y <= b[3]:
                    self.lock_point = None
                    self._lock_track(t)
                    break

        tgt = next((t for t in self.tracks if t.id == self.target_id), None)
        # 4) sem alvo: escolhe a pessoa maior e mais central (só seguindo)
        if tgt is None and self.target_id is None:
            if self.following:
                cands = [t for t in visible if t.confirmed]
                if cands:
                    def score(t):
                        b = t.norm
                        return (b[3] - b[1]) * (1.2 - abs((b[0] + b[2]) / 2 - 0.5))
                    self._lock_track(max(cands, key=score))
            return

        # 5) alvo visto neste quadro
        if tgt is not None and tgt.last_ts == ts:
            self.target = tgt.norm
            self.target_seen = time.monotonic()
            self.target_frame_ts = ts
            for t in visible:
                if t is not tgt:
                    self.covisible.add(t.id)        # vista junto com o alvo = com certeza é outra pessoa
            oi = next((i for i, t in matched.items() if t is tgt), None)
            if oi is not None and isolated[oi] and _app_dist(self.target_ref, obs[oi][2]) < 0.25:
                self.target_ref = _app_blend(self.target_ref, obs[oi][2], 0.03)
            return

        # 6) alvo fora de vista: só troca de pessoa se for claramente o mesmo (roupa) e plausível
        missing = (ts - tgt.last_ts) if tgt is not None else 99.0
        if missing < 0.8:
            return
        ref_cx = tgt.predict_cx(ts) if tgt is not None else None
        ref_w = tgt.w if tgt is not None else None
        scored = []
        for t in visible:
            if t.id in self.covisible or (tgt is not None and t is tgt):
                continue
            oi = next((i for i, m in matched.items() if m is t), None)
            if oi is None:
                continue
            ad = _app_dist(self.target_ref, obs[oi][2])
            if ref_cx is not None:
                reach = (1.5 + 2.0 * min(missing, 4.0)) * ref_w
                if abs(t.cx - ref_cx) > reach:
                    continue
            scored.append((ad, t))
        scored.sort(key=lambda x: x[0])
        # uma única pessoa plausível por perto (e confirmada): aceita uma roupa "parecida"
        # (a luz do palco muda a cor); com mais de uma, exige roupa bem compatível
        single_ok = (len(scored) == 1 and len(visible) == 1 and scored[0][1].confirmed
                     and scored[0][0] < 0.45 and ref_cx is not None)
        if scored and (single_ok or (scored[0][0] < 0.30 and
                                     (len(scored) == 1 or scored[1][0] - scored[0][0] > 0.08))):
            t = scored[0][1]
            self.log(f"Alvo reencontrado (pessoa #{t.id}, roupa compatível).")
            ref = self.target_ref
            self._lock_track(t)
            self.target_ref = ref                   # mantém a roupa de referência original

    # ---------------------------------------------------------------- controle
    def _control_loop(self):
        """Roda o laço de controle; se der um erro inesperado, PARA a câmera e recomeça."""
        while self.running:
            try:
                self._control_loop_inner()
                return
            except Exception as e:  # noqa
                try:
                    self.cam.stop_all()
                except Exception:
                    pass
                self.status = f"erro no controle: {e}"
                self.log(f"Rastreio: erro no controle ({e}); câmera parada, retomando.")
                time.sleep(0.5)

    def _control_loop_inner(self):
        # sem "liga-desliga" abaixo da velocidade mínima: isso dá trancos na imagem
        mp = SpeedMapper(self.cal.pan, dither=True, zero_pwm=False)
        mt = SpeedMapper(self.cal.tilt, dither=True, zero_pwm=False)
        tick = 0.04
        last = time.monotonic()
        last_obs_ts = 0.0
        stale = False
        while self.running:
            now = time.monotonic()
            dt = max(1e-3, now - last)
            last = now
            if not self.following:
                time.sleep(tick)
                continue
            # segurança: sem leitura de posição recente, qualquer correção seria "às cegas"
            if self.cam.state_age() > STALE_S:
                if not stale:
                    stale = True
                    self._v = [0.0, 0.0]
                    self._zooming = 0
                    try:
                        self.cam.stop_all()
                    except Exception:
                        pass
                self.status = "sem posição da câmera — parado"
                time.sleep(tick)
                continue
            stale = False
            with self._lock:
                target = self.target
                obs_ts = self.target_frame_ts
                seen = self.target_seen
            st = self.cam.get_state()
            pw, th = self.fov.at(st.zoom)
            want = [0.0, 0.0]
            framing = FRAMINGS.get(self.s.framing, FRAMINGS["Americano (joelhos)"])
            if target is None:
                self.status = "procurando pessoa…"
                self._exiting = False
                self._zooming = 0
            elif now - seen > (self.s.exit_follow_s if self._exiting else self.s.lost_timeout):
                self._exiting = False
                self.status = ("alvo fora de vista — abrindo o zoom" if self.s.auto_zoom
                               else "alvo fora de vista — aguardando")
                # perdeu: abre o zoom devagar para reencontrar (se o zoom automático estiver ligado)
                self._zooming = -1 if (self.s.auto_zoom and st.zoom > 0 and now - seen < 8) else 0
                self._zoom_speed = 2
            else:
                self.status = "seguindo"
                # ---- 1) nova observação: guarda em coordenadas do palco
                if obs_ts != last_obs_ts:
                    last_obs_ts = obs_ts
                    if self._obs_tid != self.target_id:
                        self._obs.clear()
                        self._obs_tid = self.target_id
                        self._vy_since = None
                    cap_ts = obs_ts - self.s.video_latency           # instante real do quadro
                    at_frame = self.cam.state_at(cap_ts)
                    fpw, fth = self.fov.at(at_frame.zoom)
                    hx = (target[0] + target[2]) / 2
                    self._obs.append(dict(
                        ts=cap_ts,
                        wx=at_frame.pan + (hx - 0.5) * fpw,
                        wtop=at_frame.tilt - (target[1] - 0.5) * fth,
                        ww=(target[2] - target[0]) * fpw,
                        wh=(target[3] - target[1]) * fth,
                        cut_top=target[1] < 0.02,
                        cut_side=target[0] < 0.01 or target[2] > 0.99,
                        cut_feet=target[3] > 0.98))
                    while self._obs and cap_ts - self._obs[0]["ts"] > 3.0:
                        self._obs.popleft()
                obs = list(self._obs)
                tnow = now - self.s.video_latency
                recent = [o for o in obs if tnow - o["ts"] < 2.0]
                last3 = obs[-3:]
                # ---- 2) horizontal: mediana das 3 últimas (mata pulos de um quadro) + velocidade por regressão
                wx = _median([o["wx"] for o in last3])
                vx = 0.0
                fit = 0.0                       # 0..1: quão "reta" é a caminhada (R² da regressão)
                win = [o for o in obs if obs[-1]["ts"] - o["ts"] < 0.8]
                if len(win) >= 4:
                    mt_ = sum(o["ts"] for o in win) / len(win)
                    mx_ = sum(o["wx"] for o in win) / len(win)
                    den = sum((o["ts"] - mt_) ** 2 for o in win)
                    if den > 0:
                        vx = sum((o["ts"] - mt_) * (o["wx"] - mx_) for o in win) / den
                        ss = sum((o["wx"] - mx_) ** 2 for o in win)
                        res = sum((o["wx"] - mx_ - vx * (o["ts"] - mt_)) ** 2 for o in win)
                        fit = max(0.0, 1.0 - res / ss) if ss > 0 else 0.0
                vmax = 0.6 * pw
                vx = max(-vmax, min(vmax, vx))
                self.target_vel = (vx, 0.0)
                # antecipação adaptativa: quem anda firme numa direção é antecipado quase todo
                # (compensa o atraso do vídeo); movimento hesitante/parado, só um pouco
                walking = len(win) >= 6 and abs(vx) > 0.04 * pw
                # parando ou virando: a velocidade dos últimos ~0,35 s já caiu ou mudou de lado.
                # Aí antecipa MENOS que o normal, para a câmera não passar do ponto.
                short = [o for o in obs if obs[-1]["ts"] - o["ts"] < 0.35]
                braking = False
                if len(short) >= 3 and abs(vx) > 0.04 * pw:
                    ms_ = sum(o["ts"] for o in short) / len(short)
                    mxs = sum(o["wx"] for o in short) / len(short)
                    dens = sum((o["ts"] - ms_) ** 2 for o in short)
                    if dens > 0:
                        vs = sum((o["ts"] - ms_) * (o["wx"] - mxs) for o in short) / dens
                        braking = vs * vx < 0 or abs(vs) < 0.5 * abs(vx)
                ff = self.s.feedforward
                if braking:
                    ff = 0.3 * self.s.feedforward
                elif walking:
                    ff = ff + (self.s.feedforward_max - ff) * max(0.0, min(1.0, (fit - 0.6) / 0.3))
                self._ff = ff
                # saindo pela lateral do quadro na direção em que anda: a câmera continua indo
                # atrás dela (em vez de parar e esperar) por até exit_follow_s
                lo = obs[-1] if obs else None
                self._exiting = bool(lo and walking and not braking and lo["cut_side"] and
                                     ((target[2] > 0.99 and vx > 0) or (target[0] < 0.01 and vx < 0)))
                age_max = self.s.exit_follow_s if self._exiting else 0.6
                age = min(age_max, now - obs[-1]["ts"]) if obs else 0.0
                if self._exiting:
                    ff = max(ff, self.s.feedforward_max)
                    self._ff = ff
                    self.status = "seguindo (pessoa saindo do quadro)"
                cx_target = wx + vx * age * ff
                # ---- 3) vertical: posição robusta da cabeça
                #   Braços levantados só aumentam a caixa PARA CIMA; o púlpito só corta embaixo.
                #   Então a cabeça é o percentil 35 do topo (em coordenadas do palco) nos últimos 3 s:
                #   ignora mãos para cima e tremores, mas acompanha mudanças reais de altura.
                tops = [o["wtop"] for o in obs if tnow - o["ts"] < 3.0]
                head_w = _percentile(tops, 0.35) if len(tops) >= 3 else None
                head_norm = (0.5 - (head_w - st.tilt) / th) if head_w is not None else None
                # cabeça cortada de verdade: o topo da caixa fica na borda quase o tempo todo.
                # (um gesto com as mãos para cima corta só por instantes; o topo cortado é só
                # a borda da imagem, não a cabeça, então não serve para medir a altura)
                last1 = [o for o in obs if tnow - o["ts"] < 1.0]
                win3 = [o for o in obs if tnow - o["ts"] < 3.0]
                f1 = (sum(o["cut_top"] for o in last1) / len(last1)) if len(last1) >= 3 else 0.0
                f3 = (sum(o["cut_top"] for o in win3) / len(win3)) if win3 else 0.0
                cut_now = f1 >= 0.7 and (f3 >= 0.6 or (head_norm is not None and head_norm < 0.05))
                if cut_now:
                    if self._cut_since is None:
                        self._cut_since = now
                else:
                    self._cut_since = None
                cut_long = cut_now and now - self._cut_since > 1.5
                if cut_now:
                    cy_target = st.tilt + 0.2 * th               # cabeça no topo/cortada: sobe
                elif head_w is not None:
                    cy_target = head_w - (0.5 - framing.head_y) * th
                else:
                    cy_target = st.tilt                           # pouca informação: não mexe na vertical
                err = (cx_target - st.pan, cy_target - st.tilt)
                err = (max(-0.5 * pw, min(0.5 * pw, err[0])), max(-0.3 * th, min(0.3 * th, err[1])))
                # ---- 4) decide se move (zona morta com histerese)
                dzx = self.s.deadzone_x * pw
                dzy = min(max(self.s.deadzone_y, 0.13), 0.16) * th
                # o zoom mudando desloca a cabeça na imagem de forma previsível: aí a vertical
                # acompanha logo (0,4 s) e com zona morta menor; fora disso, só se durar > 1 s
                if abs(st.zoom - self._last_zoom_pos) > 20:
                    self._zoom_changed_ts = now
                self._last_zoom_pos = st.zoom
                zoom_active = self._zooming != 0 or now - self._zoom_changed_ts < 2.0
                fast_v = zoom_active or cut_now
                if fast_v:
                    dzy = 0.07 * th
                hold_v = 0.4 if fast_v else 1.0
                if not self._moving[0] and abs(err[0]) > dzx:
                    self._moving[0] = True
                elif self._moving[0] and abs(err[0]) < dzx * 0.3:
                    self._moving[0] = False
                if abs(err[1]) > dzy:
                    if self._vy_since is None:
                        self._vy_since = now
                    if not self._moving[1] and now - self._vy_since > hold_v:
                        self._moving[1] = True
                else:
                    self._vy_since = None
                    if self._moving[1] and abs(err[1]) < dzy * 0.3:
                        self._moving[1] = False
                g = min(self.s.gain, 0.75 / max(0.1, self.s.video_latency))
                if self._moving[0]:
                    want[0] = g * err[0] + self._ff * vx
                if self._moving[1]:
                    # vertical: calmo e sem antecipação; acompanhando o zoom, um pouco mais firme
                    want[1] = (0.8 if fast_v else 0.4) * g * err[1]
                # ---- 5) zoom automático, pelo tamanho médio da pessoa (2 s)
                #   - só aproxima com a pessoa bem enquadrada (senão o zoom empurra a cabeça para fora)
                #   - aproxima devagar e pausa se a inclinação não estiver acompanhando
                #   - depois de abrir por corte, espera antes de voltar a aproximar (evita o vai-e-volta)
                self._zoom_speed = 1
                if self.s.auto_zoom and recent:
                    side_cut = sum(o["cut_side"] for o in recent[-5:]) >= 4
                    feet_cut = sum(o["cut_feet"] for o in recent[-5:]) >= 4
                    if framing.full_height:
                        ratio = framing.full_height / max(_median([o["wh"] for o in recent]) / th, 1e-3)
                    else:
                        ratio = framing.width / max(_median([o["ww"] for o in recent]) / pw, 1e-3)
                    well_framed = (abs(err[0]) < 0.12 * pw and abs(err[1]) < 0.08 * th
                                   and not self._moving[0] and not cut_now)
                    if cut_long or side_cut or (framing.full_height and feet_cut):
                        self._zooming, self._zoom_speed = -1, 2      # cortada há mais de 1 s: abre
                        self._zoom_in_block = now + 5.0
                    elif self._zooming == 1:
                        if ratio < 1.12 or cut_now or abs(err[1]) > 0.12 * th or self._moving[0]:
                            self._zooming = 0                        # chegou, ou a câmera precisa alcançar
                        self._zoom_speed = 0                         # aproxima na velocidade mínima
                    elif self._zooming == -1:
                        if ratio > 1 / 1.08:
                            self._zooming = 0
                    else:
                        if ratio > 1.4 and well_framed and now > self._zoom_in_block:
                            self._zooming, self._zoom_speed = 1, 0
                        elif ratio < 1 / 1.4 and not self._moving[0]:
                            self._zooming = -1
                            self._zoom_in_block = now + 3.0
                else:
                    self._zooming = 0

            # limites de velocidade e aceleração (horizontal e vertical separados; vertical bem mais suave)
            lim = (self.s.max_speed * pw, 0.2 * th)
            acc = (self.s.accel * pw * dt, 0.25 * th * dt)
            # terminando uma correção: não deixa a velocidade cair abaixo da mínima do motor
            # (senão a câmera para antes do ponto); a mínima é bem lenta e suave
            vmin = (self.cal.pan.speed(self.cal.pan.min_level), self.cal.tilt.speed(self.cal.tilt.min_level))
            for k in range(2):
                if self._moving[k] and 0 < abs(want[k]) < vmin[k]:
                    want[k] = math.copysign(vmin[k], want[k])
            for k in range(2):
                w_ = max(-lim[k], min(lim[k], want[k]))
                # frear pode ser um pouco mais forte que arrancar: evita passar do ponto quando a
                # pessoa para, sem tranco (continua sendo uma rampa)
                a_ = acc[k] * (self.s.brake_ratio if abs(w_) < abs(self._v[k]) or w_ * self._v[k] < 0 else 1.0)
                self._v[k] += max(-a_, min(a_, w_ - self._v[k]))
                if want[k] == 0 and abs(self._v[k]) < acc[k]:
                    self._v[k] = 0.0
            pd, pl = mp.choose(self._v[0])
            td, tl = mt.choose(self._v[1])
            if self.log_path:
                try:
                    if self._logf is None:
                        new = not os.path.exists(self.log_path)
                        self._logf = open(self.log_path, "a", encoding="utf-8")
                        if new:
                            self._logf.write("t;status;x1;y1;x2;y2;pan;tilt;zoom;vpan;vtilt;zooming;want_pan;want_tilt\n")
                    tb = target if target else (0, 0, 0, 0)
                    self._logf.write(f"{now:.3f};{self.status};{tb[0]:.3f};{tb[1]:.3f};{tb[2]:.3f};{tb[3]:.3f};"
                                     f"{st.pan};{st.tilt};{st.zoom};{self._v[0]:.1f};{self._v[1]:.1f};"
                                     f"{self._zooming};{want[0]:.1f};{want[1]:.1f}\n")
                except Exception:
                    pass
            try:
                self.cam.drive(pd, td, pl, tl)
                if self.s.auto_zoom:
                    self.cam.zoom(self._zooming, self._zoom_speed if self._zooming else 0)
            except Exception:
                pass
            time.sleep(max(0.0, tick - (time.monotonic() - now)))
        try:
            self.cam.stop_all()
        except Exception:
            pass

    # ---------------------------------------------------------------- desenho
    def draw_overlay(self, frame):
        """Desenha as pessoas (com número), o alvo e a zona morta no quadro (in-place)."""
        h, w = frame.shape[:2]
        with self._lock:
            tracks = [(t.id, t.norm, t.last_ts) for t in self.tracks]
            det_ts = self.det_ts
            target_id = self.target_id
        framing = FRAMINGS.get(self.s.framing, FRAMINGS["Americano (joelhos)"])
        for tid, b, lts in tracks:
            if det_ts - lts > 0.3:
                continue
            p1, p2 = (int(b[0] * w), int(b[1] * h)), (int(b[2] * w), int(b[3] * h))
            if tid == target_id:
                color = (80, 220, 80) if self.following else (0, 200, 255)
                cv2.rectangle(frame, p1, p2, color, 2)
                label = f"ALVO #{tid}"
            else:
                color = (170, 170, 170)
                cv2.rectangle(frame, p1, p2, color, 1)
                label = f"#{tid}"
            ty = p1[1] - 4 if p1[1] > 14 else p1[1] + 14
            cv2.putText(frame, label, (p1[0] + 2, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(frame, label, (p1[0] + 2, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
        if self.following:
            cx, cy = w // 2, int(framing.head_y * h)
            dx, dy = int(self.s.deadzone_x * w), int(self.s.deadzone_y * h)
            cv2.rectangle(frame, (cx - dx, cy - dy), (cx + dx, cy + dy), (255, 160, 60), 1)
            cv2.drawMarker(frame, (cx, cy), (255, 160, 60), cv2.MARKER_CROSS, 10, 1)
        return frame

    def settings_dict(self):
        return asdict(self.s)
