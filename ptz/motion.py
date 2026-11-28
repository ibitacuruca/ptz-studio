"""
Presets de movimento: trajetórias gravadas ou montadas por keyframes,
reproduzidas em malha fechada (o player compara a posição real com a
planejada e corrige a velocidade em tempo real).
"""
import math
import threading
import time
from dataclasses import dataclass, field, asdict

from .calibration import Calibration, SpeedMapper

AXES = ("pan", "tilt", "zoom")
STALE_S = 0.8          # leitura de posição mais velha que isso: para a câmera
STALE_ABORT_S = 3.0    # sem posição por mais tempo que isso: interrompe o preset


# ---------------------------------------------------------------------- easing
def ease_linear(x): return x
def ease_in(x): return x * x * x
def ease_out(x): return 1 - (1 - x) ** 3
def ease_in_out(x): return 0.5 - 0.5 * math.cos(math.pi * x)


def ease_smooth(x):  # "smootherstep": velocidade e aceleração zero nas pontas
    return x * x * x * (x * (x * 6 - 15) + 10)


EASINGS = {
    "suave": ease_smooth,
    "entrada-saída": ease_in_out,
    "acelerar": ease_in,
    "desacelerar": ease_out,
    "linear": ease_linear,
}


# ---------------------------------------------------------------------- trajetória
@dataclass
class Trajectory:
    t: list
    pan: list
    tilt: list
    zoom: list

    @property
    def duration(self):
        return self.t[-1] if self.t else 0.0

    def _idx(self, tt):
        ts = self.t
        if tt <= ts[0]:
            return 0, 0.0
        if tt >= ts[-1]:
            return len(ts) - 2, 1.0
        lo, hi = 0, len(ts) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if ts[mid] <= tt:
                lo = mid
            else:
                hi = mid
        span = ts[hi] - ts[lo]
        return lo, (tt - ts[lo]) / span if span else 0.0

    def at(self, tt):
        if len(self.t) == 1:
            return self.pan[0], self.tilt[0], self.zoom[0]
        i, f = self._idx(tt)
        return tuple(getattr(self, a)[i] + f * (getattr(self, a)[i + 1] - getattr(self, a)[i]) for a in AXES)

    def velocity(self, tt, h=0.06):
        a = self.at(max(0.0, tt - h))
        b = self.at(min(self.duration, tt + h))
        span = min(self.duration, tt + h) - max(0.0, tt - h)
        if span <= 0:
            return 0.0, 0.0, 0.0
        return tuple((b[k] - a[k]) / span for k in range(3))

    def peak_velocity(self):
        peak = [0.0, 0.0, 0.0]
        for i in range(1, len(self.t)):
            dt = self.t[i] - self.t[i - 1]
            if dt <= 0:
                continue
            for k, a in enumerate(AXES):
                v = abs(getattr(self, a)[i] - getattr(self, a)[i - 1]) / dt
                peak[k] = max(peak[k], v)
        return tuple(peak)

    def start(self):
        return self.pan[0], self.tilt[0], self.zoom[0]

    def end(self):
        return self.pan[-1], self.tilt[-1], self.zoom[-1]

    def to_json(self):
        return asdict(self)

    @staticmethod
    def from_json(d):
        return Trajectory(d["t"], d["pan"], d["tilt"], d["zoom"])


def resample(samples, rate=50.0):
    """samples: lista de (t, pan, tilt, zoom) com t irregular -> Trajectory uniforme."""
    if not samples:
        return Trajectory([0.0], [0], [0], [0])
    t0 = samples[0][0]
    raw = Trajectory([s[0] - t0 for s in samples], [s[1] for s in samples],
                     [s[2] for s in samples], [s[3] for s in samples])
    n = max(2, int(raw.duration * rate) + 1)
    out = Trajectory([], [], [], [])
    for i in range(n):
        tt = raw.duration * i / (n - 1)
        p, ti, z = raw.at(tt)
        out.t.append(tt)
        out.pan.append(p)
        out.tilt.append(ti)
        out.zoom.append(z)
    return out


def smooth(traj: Trajectory, window_s=0.25):
    """Suavização gaussiana simples (tira a 'tremedeira' do joystick)."""
    if len(traj.t) < 3 or window_s <= 0:
        return traj
    dt = traj.t[1] - traj.t[0]
    half = max(1, int(window_s / dt / 2))
    sigma = half / 2.0
    w = [math.exp(-(k * k) / (2 * sigma * sigma)) for k in range(-half, half + 1)]
    out = Trajectory(list(traj.t), [], [], [])
    n = len(traj.t)
    for a in AXES:
        src = getattr(traj, a)
        dst = getattr(out, a)
        for i in range(n):
            acc = ws = 0.0
            for k, wk in zip(range(-half, half + 1), w):
                j = min(n - 1, max(0, i + k))
                acc += src[j] * wk
                ws += wk
            dst.append(acc / ws)
        # mantém pontas exatas
        dst[0], dst[-1] = src[0], src[-1]
    return out


def trim_idle(samples, tol=(2, 2, 15)):
    """Remove o tempo parado antes do início e depois do fim do movimento."""
    if len(samples) < 3:
        return samples

    def moved(a, b):
        return any(abs(a[k + 1] - b[k + 1]) > tol[k] for k in range(3))

    first, last = 0, len(samples) - 1
    while first < last and not moved(samples[first], samples[0]):
        first += 1
    while last > first and not moved(samples[last], samples[-1]):
        last -= 1
    return samples[max(0, first - 1): last + 2]


# ---------------------------------------------------------------------- keyframes
@dataclass
class Keyframe:
    pan: float
    tilt: float
    zoom: float
    duration: float = 3.0      # tempo para chegar a este ponto vindo do anterior
    easing: str = "suave"
    hold: float = 0.0          # pausa depois de chegar


def keyframes_to_trajectory(kfs, rate=50.0) -> Trajectory:
    out = Trajectory([0.0], [kfs[0].pan], [kfs[0].tilt], [kfs[0].zoom])
    t = 0.0
    if kfs[0].hold > 0:
        t += kfs[0].hold
        out.t.append(t); out.pan.append(kfs[0].pan); out.tilt.append(kfs[0].tilt); out.zoom.append(kfs[0].zoom)
    for a, b in zip(kfs, kfs[1:]):
        ease = EASINGS.get(b.easing, ease_smooth)
        steps = max(2, int(b.duration * rate))
        for i in range(1, steps + 1):
            f = ease(i / steps)
            out.t.append(t + b.duration * i / steps)
            out.pan.append(a.pan + (b.pan - a.pan) * f)
            out.tilt.append(a.tilt + (b.tilt - a.tilt) * f)
            out.zoom.append(a.zoom + (b.zoom - a.zoom) * f)
        t += b.duration
        if b.hold > 0:
            t += b.hold
            out.t.append(t); out.pan.append(b.pan); out.tilt.append(b.tilt); out.zoom.append(b.zoom)
    return out


# ---------------------------------------------------------------------- gravador
class Recorder:
    def __init__(self, cam):
        self.cam = cam
        self.samples = []
        self.recording = False

    def _on_state(self, st):
        if self.recording:
            self.samples.append((st.ts, st.pan, st.tilt, st.zoom))

    def start(self):
        self.samples = []
        self.recording = True
        self.cam.add_listener(self._on_state)

    def stop(self, smoothing=0.25) -> Trajectory:
        self.recording = False
        self.cam.remove_listener(self._on_state)
        s = trim_idle(self.samples)
        return smooth(resample(s), smoothing)


# ---------------------------------------------------------------------- player
@dataclass
class PlayerSettings:
    kp: float = 2.0             # ganho de correção de posição (1/s)
    lookahead: float = 0.08     # compensação do atraso de comando (s)
    tick: float = 0.04          # período do laço de controle (s)
    dither: bool = True
    final_fix: bool = True      # correção absoluta ao final
    goto_start: bool = True


class Player:
    def __init__(self, cam, calibration: Calibration, settings: PlayerSettings = None):
        self.cam = cam
        self.cal = calibration
        self.s = settings or PlayerSettings()
        self.stop_event = threading.Event()
        self.thread = None
        self.playing = False
        self.last_report = {}

    def play_async(self, traj, speed=1.0, on_progress=None, on_done=None):
        self.stop()
        self.stop_event = threading.Event()

        def run():
            try:
                rep = self.play(traj, speed, on_progress)
            except Exception as e:  # noqa
                rep = {"erro": str(e)}
            if on_done:
                on_done(rep)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=1.0)

    def play(self, traj: Trajectory, speed=1.0, on_progress=None):
        cam, s = self.cam, self.s
        self.playing = True
        mp = SpeedMapper(self.cal.pan, s.dither)
        mt = SpeedMapper(self.cal.tilt, s.dither)
        mz = SpeedMapper(self.cal.zoom, s.dither)
        errors = []
        try:
            if s.goto_start:
                p0, t0_, z0 = traj.start()
                ok = cam.goto_and_wait(round(p0), round(t0_), round(z0), timeout=12, stop_event=self.stop_event)
                if self.stop_event.is_set():
                    return {"interrompido": True}
                time.sleep(0.15)

            dur = traj.duration / speed
            t_start = time.monotonic()
            stale_since = None
            while True:
                if self.stop_event.is_set():
                    break
                now = time.monotonic()
                el = now - t_start
                if el >= dur:
                    break
                # segurança: sem leitura de posição recente, não dá para corrigir o movimento.
                # Para a câmera e espera; se demorar demais, desiste do preset.
                if cam.state_age() > STALE_S:
                    if stale_since is None:
                        cam.stop_all()
                    stale_since = stale_since or now
                    if now - stale_since > STALE_ABORT_S:
                        raise RuntimeError("a câmera parou de informar a posição; movimento interrompido")
                    t_start += s.tick          # "pausa" o relógio do preset enquanto espera
                    time.sleep(s.tick)
                    continue
                stale_since = None
                st = cam.get_state()
                # posição planejada no instante em que a leitura foi feita
                tp_meas = max(0.0, (st.ts - t_start) * speed)
                target = traj.at(min(traj.duration, tp_meas))
                vff = traj.velocity(min(traj.duration, (el + s.lookahead) * speed))
                cur = (st.pan, st.tilt, st.zoom)
                err = [target[k] - cur[k] for k in range(3)]
                if st.ts >= t_start:
                    errors.append((abs(err[0]), abs(err[1]), abs(err[2])))
                v = [vff[k] * speed + s.kp * err[k] for k in range(3)]

                pd, pl = mp.choose(v[0])
                td, tl = mt.choose(v[1])
                zd, zl = mz.choose(v[2])
                cam.drive(pd, td, pl, tl)
                cam.zoom(zd, zl)
                if on_progress:
                    on_progress(el / dur)
                time.sleep(max(0.0, s.tick - (time.monotonic() - now)))

            cam.stop_all()
            if s.final_fix and not self.stop_event.is_set():
                pe, te, ze = traj.end()
                time.sleep(0.12)
                st = cam.get_state()
                if abs(st.pan - pe) > 3 or abs(st.tilt - te) > 3 or abs(st.zoom - ze) > 60:
                    cam.goto(round(pe), round(te), round(ze), pan_speed=3, tilt_speed=3)
            if on_progress:
                on_progress(1.0)
        except BaseException:
            # qualquer erro no meio do movimento: a câmera NÃO pode ficar girando sozinha
            try:
                cam.stop_all()
            except Exception:
                pass
            raise
        finally:
            self.playing = False
        if errors:
            n = len(errors)
            rep = {
                "erro_medio_pan": sum(e[0] for e in errors) / n,
                "erro_medio_tilt": sum(e[1] for e in errors) / n,
                "erro_medio_zoom": sum(e[2] for e in errors) / n,
                "erro_max_pan": max(e[0] for e in errors),
                "erro_max_tilt": max(e[1] for e in errors),
                "amostras": n,
            }
        else:
            rep = {}
        if self.stop_event.is_set():
            rep["interrompido"] = True
        self.last_report = rep
        return rep


# ---------------------------------------------------------------------- preset
@dataclass
class MotionPreset:
    name: str
    kind: str                      # "gravado" | "keyframes"
    trajectory: Trajectory = None
    keyframes: list = field(default_factory=list)
    speed: float = 1.0
    hotkey: str = ""

    def build(self) -> Trajectory:
        if self.kind == "keyframes":
            return keyframes_to_trajectory(self.keyframes)
        return self.trajectory

    def to_json(self):
        d = {"name": self.name, "kind": self.kind, "speed": self.speed, "hotkey": self.hotkey}
        if self.kind == "keyframes":
            d["keyframes"] = [asdict(k) for k in self.keyframes]
        else:
            d["trajectory"] = self.trajectory.to_json()
        return d

    @staticmethod
    def from_json(d):
        p = MotionPreset(d["name"], d["kind"], speed=d.get("speed", 1.0), hotkey=d.get("hotkey", ""))
        if p.kind == "keyframes":
            p.keyframes = [Keyframe(**k) for k in d["keyframes"]]
        else:
            p.trajectory = Trajectory.from_json(d["trajectory"])
        return p
