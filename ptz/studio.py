"""
PTZ Studio sem janela: o mesmo "cérebro" do app.py (câmera, vídeo, presets, rastreio,
calibrações, ajustes de imagem), mas sem Tkinter, para a versão web (servidor_web.py).

Tudo aqui é thread-safe o bastante para ser chamado pelo servidor web: comandos curtos
rodam na hora; os longos (conectar, calibrar, carregar o detector) abrem uma thread própria
e informam o progresso pelo estado (snapshot()) e pelo registro (logs).

Segurança específica da versão web: o navegador pode fechar ou perder a rede no meio de
um movimento. Por isso os movimentos manuais (setas, controle de videogame) só valem
enquanto o navegador continua mandando o comando; se ele parar de mandar por
MANUAL_TIMEOUT_S, a câmera para sozinha (watchdog).
"""
import collections
import json
import os
import threading
import time

from . import storage
from .calibration import Calibration, run_calibration
from .camera import Camera
from .motion import Keyframe, MotionPreset, Player, PlayerSettings, Recorder, keyframes_to_trajectory
from .video import HAVE_CV2, VideoSource

if HAVE_CV2:
    import cv2
    import numpy as np
    from .tracking import FRAMINGS, FovModel, Tracker, TrackSettings, calibrate_fov
else:  # pragma: no cover
    cv2 = None
    FRAMINGS = {}

MANUAL_TIMEOUT_S = 0.6       # sem notícia do navegador por esse tempo durante um movimento manual: para
HOTKEYS = [f"F{i}" for i in range(1, 13)]
SIM_PORT = 52391             # porta do simulador da versão web (não briga com a câmera real)

# padrões do controle de videogame no navegador (Gamepad API, layout "standard")
WEB_PAD_DEFAULT = {
    "pan": {"axis": 0, "invert": False},
    "tilt": {"axis": 1, "invert": True},        # analógico para cima = valor negativo
    "zoom": {"axis": 3, "invert": True},
    "zoom_in": 7, "zoom_out": 6,                 # gatilhos RT / LT
    "buttons": {"0": "focus", "1": "stop", "2": "record", "3": "follow",
                "4": "preset1", "5": "preset2", "12": "preset3", "13": "preset4", "8": "home"},
}
PAD_ACTIONS = {
    "": "(nada)", "stop": "PARAR TUDO", "follow": "Seguir pessoa (liga/desliga)",
    "record": "Gravar movimento (liga/desliga)", "focus": "Foco: um toque", "home": "Home (centro)",
    "preset1": "Preset 1 da lista", "preset2": "Preset 2 da lista", "preset3": "Preset 3 da lista",
    "preset4": "Preset 4 da lista", "release": "Soltar alvo",
}


def _cpu_has_avx2():
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="ignore") as f:
            return " avx2" in f.read()
    except OSError:
        return True      # Windows/Mac: assume processador moderno


class StudioError(Exception):
    """Erro com mensagem para mostrar ao operador."""


class SimVideo:
    """Vídeo de mentira para o simulador: uma grade que anda conforme a posição da câmera
    virtual. Serve para testar o preview, o clique-para-apontar e o rastreio sem câmera."""

    def __init__(self, cam, fps=15):
        self.cam = cam
        self.fps_target = fps
        self.frame = None
        self.frame_ts = 0.0
        self.frame_size = (640, 360)
        self.fps = 0.0
        self.status = "parado"
        self.running = False
        self.url = "simulador"
        self.transport = "sim"

    def start(self):
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()
        return True

    def stop(self):
        self.running = False

    def latest(self):
        return self.frame, self.frame_ts

    def _loop(self):
        w, h = self.frame_size
        n, t0 = 0, time.monotonic()
        while self.running:
            st = self.cam.get_state()
            k = 1.0 + st.zoom / 16384 * 9.0          # "zoom": a grade fica maior
            fw, fh = 920 / k, 518 / k                # campo de visão em unidades da câmera
            img = np.full((h, w, 3), (40, 34, 30), np.uint8)
            step = 100
            x0 = st.pan - fw / 2
            y0 = st.tilt + fh / 2
            gx = (int(x0 // step) + 1) * step
            while gx < x0 + fw:
                x = int((gx - x0) / fw * w)
                cv2.line(img, (x, 0), (x, h), (90, 90, 90), 1)
                cv2.putText(img, str(gx), (x + 3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (150, 150, 150), 1)
                gx += step
            gy = (int((y0 - fh) // step) + 1) * step
            while gy < y0:
                y = int((y0 - gy) / fh * h)
                cv2.line(img, (0, y), (w, y), (90, 90, 90), 1)
                gy += step
            cv2.putText(img, "SIMULADOR", (10, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (120, 200, 255), 2)
            cv2.drawMarker(img, (w // 2, h // 2), (120, 200, 255), cv2.MARKER_CROSS, 16, 1)
            self.frame = img
            self.frame_ts = time.monotonic()
            self.status = "ao vivo"
            n += 1
            if n >= 15:
                now = time.monotonic()
                self.fps = n / (now - t0)
                n, t0 = 0, now
            time.sleep(1.0 / self.fps_target)
        self.status = "parado"


class Studio:
    def __init__(self, echo=True):
        self.echo = echo
        self.lock = threading.RLock()
        self.cfg = storage.load_config()
        self.cal = Calibration.load(storage.CALIB_FILE)
        self.presets = storage.load_presets()
        self.presets_ver = 1
        self.fov = FovModel.load(storage.FOV_FILE) if HAVE_CV2 else None
        self.cam = None
        self.player = None
        self.recorder = None
        self.record_t0 = 0.0
        self.sim = None
        self.sim_video = False
        self.connecting = False
        self.user_disconnected = False
        self.video = None
        self.video_kind = None
        self.video_paused = False
        self.tracker = None
        self.track_starting = False
        self.busy = None               # None | "calib" | "fov"
        self.busy_stop = None
        self.progress = (0.0, "")
        self.playing_name = ""
        self.logs = collections.deque(maxlen=400)
        self.log_seq = 0
        self._manual = {"pt": 0.0, "zoom": 0.0}   # prazo (monotonic) do último comando manual
        self._pad_moving = False
        self._pad_zooming = False
        self._ndi_probe_gen = 0
        self.img_ctl = None
        self.img_lock = threading.Lock()
        # preview (JPEG) para o navegador
        self.viewers = 0
        self.jpeg = (0, None)
        self._jpeg_cond = threading.Condition()
        self._closing = False
        threading.Thread(target=self._watchdog, daemon=True).start()
        threading.Thread(target=self._encoder_loop, daemon=True).start()
        self.log("PTZ Studio (versão web) iniciado. Dados em " + storage.BASE)
        if not self.cal.calibrated:
            self.log("Atenção: velocidades ainda não calibradas. Rode 'Calibrar velocidades' depois de "
                     "conectar (ou copie o calibracao.json do PC).")

    # ================================================================== utilitários
    def log(self, msg):
        with self.lock:
            self.log_seq += 1
            self.logs.append((self.log_seq, time.strftime("%H:%M:%S"), str(msg)))
        if self.echo:
            print(msg, flush=True)

    def logs_since(self, seq):
        with self.lock:
            return [{"seq": s, "t": t, "msg": m} for s, t, m in self.logs if s > seq]

    def save_cfg(self):
        try:
            storage.save_config(self.cfg)
        except OSError as e:
            self.log(f"Não consegui salvar a configuração: {e}")

    def _need_cam(self):
        if not self.cam:
            raise StudioError("Conecte a câmera primeiro.")
        return self.cam

    def _bg(self, fn, *a):
        """Roda fn numa thread e registra o erro, se houver."""
        def run():
            try:
                fn(*a)
            except StudioError as e:
                self.log(str(e))
            except Exception as e:  # noqa
                self.log(f"Erro: {e}")
        threading.Thread(target=run, daemon=True).start()

    # ================================================================== conexão
    def connect(self, host=None, port=None, quiet=False):
        with self.lock:
            if self.cam or self.connecting:
                raise StudioError("Já está conectado (ou conectando).")
            self.connecting = True
            self.user_disconnected = False
        host = (host or self.cfg.get("host") or "").strip()
        port = int(port or self.cfg.get("port") or 52381)
        same = (host, port) == (self.cfg.get("host"), self.cfg.get("port"))
        mode = self.cfg.get("mode", "auto") if same else "auto"
        if not quiet:
            self.log(f"Conectando em {host}:{port}…")

        def work():
            try:
                cam = Camera(host, port, mode=mode, log=None if quiet else self.log)
                ok = cam.connect()
            except Exception as e:  # noqa
                ok, cam = False, None
                if not quiet:
                    self.log(f"Falha ao conectar: {e}")
            if not ok:
                if cam:
                    if not quiet:
                        self.log(f"Falha ao conectar: {cam.last_error}.")
                    cam.close()
                if not quiet:
                    self.log("Verifique se a câmera está ligada, se o servidor está na rede dela (192.168.10.x) "
                             "e se nenhum outro programa no servidor usa a porta 52381.")
                with self.lock:
                    self.connecting = False
                return
            with self.lock:
                self.cam = cam
                self.player = Player(cam, self.cal, PlayerSettings())
                self.recorder = Recorder(cam)
                self.connecting = False
            if host != "127.0.0.1":
                self.cfg.update(host=host, port=cam.port, mode=cam.mode)
                self.save_cfg()
            self.log(f"Conectado ({cam.visca.MODES[cam.mode]}, porta {cam.port}).")
            self.start_video()
        threading.Thread(target=work, daemon=True).start()

    def keep_connected(self, interval=60.0):
        """Versão servidor: conecta sozinho na câmera salva e tenta de novo a cada `interval` s
        enquanto ela não responder (ex.: o servidor ligou antes da câmera). Para de tentar se
        alguém clicar em Desconectar."""
        def loop():
            first = True
            while not self._closing:
                if not (self.cam or self.connecting or self.user_disconnected) and self.cfg.get("host"):
                    try:
                        self.connect(quiet=not first)
                    except StudioError:
                        pass
                    first = False
                for _ in range(int(interval * 2)):
                    if self._closing:
                        return
                    time.sleep(0.5)
        threading.Thread(target=loop, daemon=True).start()

    def disconnect(self):
        with self.lock:
            self.user_disconnected = True
            cam = self.cam
            if not cam:
                return
            self.cam = None
        self._cancel_busy()
        if self.player:
            self.player.stop()
        if self.tracker:
            self.tracker.stop()
            self.tracker = None
        if self.video:
            self.video.stop()
            self.video = None
        self.video_kind = None
        self.video_paused = False
        self.img_ctl = None
        try:
            cam.close()
        except Exception:
            pass
        self.player = None
        self.recorder = None
        self.log("Desconectado.")

    def start_simulator(self):
        """Câmera virtual (e vídeo de mentira) para testar sem a câmera real."""
        if self.connecting:
            raise StudioError("Espere a tentativa de conexão atual terminar.")
        if self.cam:
            self.disconnect()
        if not self.sim:
            from .sim_camera import SimCamera
            try:
                self.sim = SimCamera("127.0.0.1", SIM_PORT)
            except OSError:
                try:
                    self.sim = SimCamera("127.0.0.1", 0)    # porta ocupada/reservada: qualquer livre
                except OSError as e:
                    raise StudioError(f"Não foi possível iniciar o simulador: {e}")
            threading.Thread(target=self.sim.serve, daemon=True).start()
            self.log(f"Simulador iniciado em 127.0.0.1:{self.sim.port}.")
        self.sim_video = True
        self.connect("127.0.0.1", self.sim.port)

    # ================================================================== vídeo
    def _latencies(self):
        lat = {"rtsp": (self.fov.latency if (self.fov and self.fov.latency) else 0.6), "ndi": 0.25, "sim": 0.0}
        try:
            if os.path.exists(storage.LATENCY_FILE):
                with open(storage.LATENCY_FILE, encoding="utf-8") as f:
                    d = json.load(f)
                lat["ndi"] = d.get("ndi", lat["ndi"])
                lat["rtsp"] = d.get("rtsp", lat["rtsp"])
        except Exception:
            pass
        return lat

    def _use_video(self, src, kind):
        old = self.video
        self.video = src
        self.video_kind = kind
        if old is not None and old is not src:
            old.stop()
        if self.tracker:
            self.tracker.video = src
        self.cfg["video_latency"] = round(self._latencies().get(kind, 0.5), 2)
        self._apply_track_settings()

    def start_video(self):
        cam = self.cam
        if not cam:
            return
        if not HAVE_CV2:
            self.log("Preview desativado: OpenCV não instalado.")
            return
        if cam.host == "127.0.0.1" and self.sim_video:
            src = SimVideo(cam)
            self._use_video(src, "sim")
            src.start()
            return
        host = cam.host
        mode = self.cfg.get("video_source", "Automático")

        def start_rtsp():
            url = self.cfg.get("rtsp_url") if self.cfg.get("host") == host else None
            self.log("Abrindo o vídeo da câmera (RTSP)…")
            src = VideoSource(url=url, host=host, transport=self.cfg.get("rtsp_transport", "tcp"),
                              log=self.log, max_width=self.cfg.get("web_video_width", 640))
            self._use_video(src, "rtsp")
            src.start()

            def remember():
                end = time.monotonic() + 30
                while time.monotonic() < end and src.running and src.status != "ao vivo":
                    time.sleep(0.5)
                if src.status == "ao vivo" and (self.cfg.get("rtsp_url"), self.cfg.get("rtsp_transport")) \
                        != (src.url, src.transport):
                    self.cfg["rtsp_url"] = src.url
                    self.cfg["rtsp_transport"] = src.transport
                    self.save_cfg()
            threading.Thread(target=remember, daemon=True).start()

        if mode == "RTSP":
            start_rtsp()
            return
        from .ndi import BANDWIDTH_HIGHEST, BANDWIDTH_LOWEST, NDISource
        bw = BANDWIDTH_LOWEST if self.cfg.get("ndi_bandwidth") == "lowest" else BANDWIDTH_HIGHEST
        src = NDISource(name=self.cfg.get("ndi_name"), host=host, log=self.log, bandwidth=bw,
                        hw_accel=self.cfg.get("ndi_hwaccel", True),
                        max_width=self.cfg.get("web_video_width", 640))
        # versão web: o padrão é o MENOR ATRASO (sem buffer). O operador pode ligar o buffer na tela
        # se preferir o vídeo mais liso, com um pouco mais de atraso.
        src.buffer_s = self.cfg.get("preview_buffer_ms", 0) / 1000.0
        src.buffer_auto = self.cfg.get("preview_buffer_auto", False)
        self.log("Abrindo o vídeo da câmera (NDI)…")
        self._use_video(src, "ndi")
        src.start()

        def watch():
            end = time.monotonic() + 12
            while time.monotonic() < end and src.status != "ao vivo" and src.running:
                if mode == "Automático" and (src.not_found or not src.running):
                    break
                time.sleep(0.3)
            if src.status == "ao vivo":
                if src.name and self.cfg.get("ndi_name") != src.name:
                    self.cfg["ndi_name"] = src.name
                    self.save_cfg()
                return
            if self.video is not src or self.cam is not cam:
                return
            if mode == "Automático":
                self.log(f"NDI não disponível ({src.status}); usando RTSP. Vou continuar procurando o NDI.")
                start_rtsp()
                self._probe_ndi_later(host, cam)
            else:
                self.log(f"NDI não disponível ({src.status}).")
        threading.Thread(target=watch, daemon=True).start()

    def _probe_ndi_later(self, host, cam):
        self._ndi_probe_gen += 1
        gen = self._ndi_probe_gen

        def probe():
            from .ndi import NDILib, pick_camera_source
            while True:
                time.sleep(30)
                if gen != self._ndi_probe_gen or self.cam is not cam or self.video_kind != "rtsp" \
                        or self.cfg.get("video_source", "Automático") != "Automático":
                    return
                try:
                    names = NDILib.get().find_sources(3.0, extra_ips=host)
                except Exception:
                    return
                if pick_camera_source(names, host):
                    self.log("NDI apareceu: voltando para o NDI.")
                    self.start_video()
                    return
        threading.Thread(target=probe, daemon=True).start()

    def set_video_options(self, source=None, buffer_ms=None, buffer_auto=None):
        changed_src = False
        if source is not None:
            if source not in ("Automático", "NDI", "RTSP"):
                raise StudioError("Fonte de vídeo inválida.")
            changed_src = source != self.cfg.get("video_source", "Automático")
            self.cfg["video_source"] = source
        if buffer_ms is not None:
            self.cfg["preview_buffer_ms"] = max(0, min(1000, int(buffer_ms)))
        if buffer_auto is not None:
            self.cfg["preview_buffer_auto"] = bool(buffer_auto)
        v = self.video
        if v is not None and hasattr(v, "buffer_auto"):
            v.buffer_auto = self.cfg.get("preview_buffer_auto", False)
            if buffer_ms is not None:
                v.buffer_s = self.cfg["preview_buffer_ms"] / 1000.0
        self.save_cfg()
        if changed_src and self.cam:
            self.start_video()

    # ------------------------------------------------------------ preview em JPEG
    def _encoder_loop(self):
        """Codifica o preview em JPEG uma vez por quadro novo, só enquanto alguém assiste.
        Todos os navegadores recebem os mesmos bytes."""
        last_ts = None
        seq = 0
        last_viewer = time.monotonic()
        last_sent = 0.0
        while not self._closing:
            fps = max(1, int(self.cfg.get("web_preview_fps", 30)))
            now = time.monotonic()
            if self.viewers > 0:
                last_viewer = now
                if self.video is None and self.video_paused and self.cam:
                    # alguém abriu a tela: religa o vídeo
                    self.video_paused = False
                    self.log("Tela aberta: religando o vídeo.")
                    self.start_video()
            elif self.video is not None and self.tracker is None and not self.busy and not self.track_starting \
                    and now - last_viewer > float(self.cfg.get("web_video_idle_s", 120)) > 0:
                # ninguém olhando e sem rastreio: desliga o vídeo para não gastar o processador do servidor
                v, self.video, self.video_kind = self.video, None, None
                v.stop()
                self.video_paused = True
                self.log("Ninguém com a tela aberta: vídeo pausado para economizar o servidor.")
            if self.viewers <= 0 or self.video is None or cv2 is None:
                time.sleep(0.1)
                continue
            v = self.video
            try:
                frame, ts = v.display_frame() if hasattr(v, "display_frame") else v.latest()
                # cada quadro novo sai na hora (sem esperar um "relógio" próprio): mandar a 25 q/s um
                # vídeo de 30 q/s pulava 1 quadro em cada 6 e o movimento ficava aos trancos
                if frame is not None and ts != last_ts and now - last_sent >= 1.0 / fps - 0.006:
                    last_ts = ts
                    last_sent = now
                    tr = self.tracker
                    if tr is not None:
                        frame = tr.draw_overlay(frame.copy())
                    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY,
                                                           int(self.cfg.get("web_jpeg_quality", 75))])
                    if ok:
                        seq += 1
                        with self._jpeg_cond:
                            self.jpeg = (seq, buf.tobytes())
                            self._jpeg_cond.notify_all()
            except Exception:
                pass
            time.sleep(0.004)

    def wait_jpeg(self, after_seq, timeout=1.0):
        with self._jpeg_cond:
            if self.jpeg[0] == after_seq:
                self._jpeg_cond.wait(timeout)
            return self.jpeg

    # ================================================================== movimento manual
    def _interrupt_auto(self, reason):
        """Movimento manual tem prioridade: para preset e rastreio."""
        if self.player and self.player.playing:
            self.player.stop()        # espera o preset soltar a câmera (senão ele a pararia depois)
        self.pause_tracking(reason)

    def jog(self, pan_dir, tilt_dir, speed=None):
        cam = self._need_cam()
        pan_dir = (pan_dir > 0) - (pan_dir < 0)
        tilt_dir = (tilt_dir > 0) - (tilt_dir < 0)
        sp = int(speed or self.cfg.get("jog_speed", 8))
        sp = max(1, min(cam.visca.pan_speed_max, sp))
        ts = max(1, min(cam.visca.tilt_speed_max, round(sp * 20 / 24)))
        if pan_dir or tilt_dir:
            self._interrupt_auto("controle manual")
            self._manual["pt"] = time.monotonic() + MANUAL_TIMEOUT_S
            cam.drive(pan_dir, tilt_dir, sp, ts)
        else:
            self._manual["pt"] = 0.0
            cam.drive(0, 0, 1, 1, force=True)

    def jog_zoom(self, d, speed=None):
        cam = self._need_cam()
        d = (d > 0) - (d < 0)
        z = int(self.cfg.get("zoom_speed", 3) if speed is None else speed)
        z = max(0, min(7, z))
        if d:
            self._manual["zoom"] = time.monotonic() + MANUAL_TIMEOUT_S
            cam.zoom(d, z)
        else:
            self._manual["zoom"] = 0.0
            cam.zoom(0, 0, force=True)

    def pad(self, pan, tilt, zoom):
        """Controle de videogame no navegador: valores já com zona morta/curva, em -1..1."""
        cam = self.cam
        if not cam:
            return
        clamp = lambda v: max(-1.0, min(1.0, float(v or 0.0)))
        pan, tilt, zoom = clamp(pan), clamp(tilt), clamp(zoom)
        v = cam.visca
        if pan or tilt:
            if not self._pad_moving:
                self._pad_moving = True
                self._interrupt_auto("controle de videogame")
            self._manual["pt"] = time.monotonic() + MANUAL_TIMEOUT_S
            pl = max(1, round(v.pan_speed_max * abs(pan))) if pan else 1
            tl = max(1, round(v.tilt_speed_max * abs(tilt))) if tilt else 1
            cam.drive((pan > 0) - (pan < 0), (tilt > 0) - (tilt < 0), pl, tl)
        elif self._pad_moving:
            self._pad_moving = False
            self._manual["pt"] = 0.0
            cam.drive(0, 0, 1, 1, force=True)
        if zoom:
            self._pad_zooming = True
            self._manual["zoom"] = time.monotonic() + MANUAL_TIMEOUT_S
            cam.zoom(1 if zoom > 0 else -1, min(7, int(round(7 * abs(zoom)))))
        elif self._pad_zooming:
            self._pad_zooming = False
            self._manual["zoom"] = 0.0
            cam.zoom(0, 0, force=True)

    def _watchdog(self):
        while not self._closing:
            time.sleep(0.05)
            now = time.monotonic()
            cam = self.cam
            for axis in ("pt", "zoom"):
                dl = self._manual[axis]
                if dl and now > dl:
                    self._manual[axis] = 0.0
                    if not cam:
                        continue
                    try:
                        if axis == "pt":
                            self._pad_moving = False
                            cam.drive(0, 0, 1, 1, force=True)
                        else:
                            self._pad_zooming = False
                            cam.zoom(0, 0, force=True)
                        self.log("Movimento parado por segurança: o navegador parou de mandar o comando "
                                 "(rede caiu ou a página foi fechada).")
                    except Exception:
                        pass

    def manual_released(self):
        """O navegador que estava movendo a câmera desconectou: para na hora."""
        cam = self.cam
        if not cam:
            return
        for axis in ("pt", "zoom"):
            if self._manual[axis]:
                self._manual[axis] = 0.0
                try:
                    if axis == "pt":
                        self._pad_moving = False
                        cam.drive(0, 0, 1, 1, force=True)
                    else:
                        self._pad_zooming = False
                        cam.zoom(0, 0, force=True)
                except Exception:
                    pass

    def stop_all(self):
        self._manual["pt"] = self._manual["zoom"] = 0.0
        self._pad_moving = self._pad_zooming = False
        self.pause_tracking("parar tudo")
        self._cancel_busy()
        if self.player:
            self.player.stop_event.set()
        if self.cam:
            self.cam.stop_all()

    def home(self):
        self._interrupt_auto("Home")
        self._need_cam().home()

    def focus_one_push(self):
        cam = self._need_cam()
        self._bg(cam.focus_once, self.log)     # pode levar 2 s: não segura a fila de movimento

    def set_speeds(self, jog_speed=None, zoom_speed=None):
        if jog_speed is not None:
            self.cfg["jog_speed"] = max(1, min(24, int(jog_speed)))
        if zoom_speed is not None:
            self.cfg["zoom_speed"] = max(0, min(7, int(zoom_speed)))
        self.save_cfg()

    def goto(self, pan, tilt, zoom=None):
        self._interrupt_auto("ir para posição")
        self._need_cam().goto(round(pan), round(tilt), None if zoom is None else round(zoom))

    # ================================================================== presets
    def _persist(self):
        storage.save_presets(self.presets)
        with self.lock:
            self.presets_ver += 1

    def presets_list(self):
        out = []
        for p in self.presets:
            try:
                dur = p.build().duration
            except Exception:
                dur = 0.0
            d = {"name": p.name, "kind": p.kind, "duration": round(dur, 2), "hotkey": p.hotkey}
            if p.kind == "keyframes":
                d["keyframes"] = [vars(k) for k in p.keyframes]
            out.append(d)
        return out

    def _preset(self, index, name=None):
        try:
            p = self.presets[int(index)]
        except (IndexError, ValueError, TypeError):
            raise StudioError("Preset não encontrado (a lista mudou?).")
        if name is not None and p.name != name:
            raise StudioError("A lista de presets mudou. Tente de novo.")
        return p

    def play_preset(self, p, speed_mult=1.0):
        cam = self._need_cam()
        if self.recorder and self.recorder.recording:
            raise StudioError("Pare a gravação antes de reproduzir.")
        if self.busy:
            raise StudioError("Espere a calibração terminar.")
        self.pause_tracking("preset de movimento")
        speed = max(0.1, min(4.0, float(speed_mult))) * p.speed
        traj = p.build()
        self.log(f"Reproduzindo '{p.name}' ({traj.duration / speed:.1f}s)…")
        pk = traj.peak_velocity()
        lim = (self.cal.pan.max_speed(), self.cal.tilt.max_speed(), self.cal.zoom.max_speed())
        fast = [n for n, v, m in zip(("pan", "tilt", "zoom"), pk, lim) if v * speed > m * 0.95]
        if fast:
            self.log("Aviso: este movimento pede mais velocidade de " + ", ".join(fast) +
                     " do que a câmera alcança. Aumente a duração ou reduza a velocidade de reprodução.")
        self.playing_name = p.name
        self.progress = (0.0, p.name)

        def prog(f):
            self.progress = (f, p.name)

        def done(rep):
            if rep.get("erro"):
                self.log(f"Erro: {rep['erro']}")
            elif rep.get("interrompido"):
                self.log("Reprodução interrompida.")
            elif "erro_medio_pan" in rep:
                self.log("Concluído. Desvio médio: pan %.1f · tilt %.1f · zoom %.0f (unidades da câmera)"
                         % (rep["erro_medio_pan"], rep["erro_medio_tilt"], rep["erro_medio_zoom"]))
            if not self.busy:
                self.progress = (0.0, "")
            self.playing_name = ""
        self.player.play_async(traj, speed, prog, done)
        return cam

    def play_index(self, index, name=None, speed=1.0):
        self.play_preset(self._preset(index, name), speed)

    def play_hotkey(self, key, speed=1.0):
        for p in self.presets:
            if p.hotkey == key:
                self.play_preset(p, speed)
                return
        raise StudioError(f"Nenhum preset com o atalho {key}.")

    def stop_preset(self):
        if self.player:
            self.player.stop_event.set()

    def preset_goto_start(self, index, name=None):
        p = self._preset(index, name)
        pa, ti, zo = p.build().start()
        self.goto(pa, ti, zo)

    def preset_rename(self, index, name, new_name):
        new_name = (new_name or "").strip()
        if not new_name:
            raise StudioError("Nome vazio.")
        p = self._preset(index, name)
        p.name = new_name[:80]
        self._persist()

    def preset_hotkey(self, index, name, key):
        p = self._preset(index, name)
        key = key or ""
        if key and key not in HOTKEYS:
            raise StudioError("Atalho inválido.")
        for o in self.presets:
            if o is not p and key and o.hotkey == key:
                o.hotkey = ""
        p.hotkey = key
        self._persist()

    def preset_delete(self, index, name):
        p = self._preset(index, name)
        self.presets.remove(p)
        self._persist()
        self.log(f"Preset '{p.name}' excluído.")

    def preset_move(self, index, name, delta):
        p = self._preset(index, name)
        i = self.presets.index(p)
        j = i + (1 if delta > 0 else -1)
        if 0 <= j < len(self.presets):
            self.presets[i], self.presets[j] = self.presets[j], self.presets[i]
            self._persist()

    # ------------------------------------------------------------ gravação
    def record_start(self):
        self._need_cam()
        if self.recorder.recording:
            return
        if self.player:
            self.player.stop_event.set()
        self.recorder.start()
        self.record_t0 = time.monotonic()
        self.log("Gravando… faça o movimento e clique em 'Parar gravação'.")

    def record_stop(self, name=None, smoothing=0.25, discard=False):
        if not (self.recorder and self.recorder.recording):
            raise StudioError("Não há gravação em andamento.")
        traj = self.recorder.stop(smoothing=max(0.0, min(1.5, float(smoothing))))
        if discard:
            self.log("Gravação descartada.")
            return None
        if traj.duration < 0.3:
            self.log("Nenhum movimento detectado na gravação.")
            return None
        name = (name or "").strip() or time.strftime("Gravação %d/%m %H:%M")
        self.presets.append(MotionPreset(name[:80], "gravado", trajectory=traj))
        self._persist()
        self.log(f"Preset '{name}' salvo ({traj.duration:.1f}s).")
        return name

    def record_toggle(self):
        if self.recorder and self.recorder.recording:
            self.record_stop()
        else:
            self.record_start()

    # ------------------------------------------------------------ keyframes
    @staticmethod
    def _kfs(raw):
        kfs = []
        for k in raw or []:
            kfs.append(Keyframe(float(k["pan"]), float(k["tilt"]), float(k["zoom"]),
                                max(0.1, min(600.0, float(k.get("duration", 3.0)))),
                                str(k.get("easing", "suave")), max(0.0, min(600.0, float(k.get("hold", 0.0))))))
        if len(kfs) < 2:
            raise StudioError("Adicione pelo menos 2 pontos.")
        return kfs

    def position(self):
        st = self._need_cam().get_state()
        return {"pan": st.pan, "tilt": st.tilt, "zoom": st.zoom}

    def kf_test(self, keyframes):
        self.play_preset(MotionPreset("teste", "keyframes", keyframes=self._kfs(keyframes)))

    def kf_save(self, name, keyframes, replace_index=None, replace_name=None):
        kfs = self._kfs(keyframes)
        name = (name or "").strip()
        if not name:
            raise StudioError("Dê um nome ao preset.")
        if replace_index is not None:
            p = self._preset(replace_index, replace_name)
            if p.kind != "keyframes":
                raise StudioError("Só presets de keyframes podem ser substituídos.")
            p.keyframes = kfs
            p.name = name[:80]
        else:
            self.presets.append(MotionPreset(name[:80], "keyframes", keyframes=kfs))
        self._persist()
        self.log(f"Preset '{name}' salvo ({keyframes_to_trajectory(kfs).duration:.1f}s).")

    # ================================================================== calibrações
    def _cancel_busy(self):
        if self.busy_stop:
            self.busy_stop.set()

    def calibrate_speeds(self):
        cam = self._need_cam()
        if self.busy:
            raise StudioError("Já há uma calibração em andamento.")
        self.pause_tracking("calibração")
        if self.player:
            self.player.stop()
        self.busy = "calib"
        self.busy_stop = threading.Event()
        self.log("Calibrando velocidades (a câmera vai girar por 1 a 2 minutos)…")

        def prog(frac, msg):
            self.progress = (frac, msg)

        def work():
            try:
                cal = run_calibration(cam, prog, self.busy_stop)
            except Exception as e:  # noqa
                cal = None
                self.log(f"Erro na calibração: {e}")
            if cal:
                self.cal = cal
                cal.save(storage.CALIB_FILE)
                if self.player:
                    self.player.cal = cal
                if self.tracker:
                    self.tracker.cal = cal
                pan = cal.pan.full()
                self.log("Calibração salva. Pan: nível 1 = %.1f u/s, nível máx = %.0f u/s; zoom: nível 0 = %.0f u/s."
                         % (pan[0][1], pan[-1][1], cal.zoom.speed(0)))
            else:
                self.log("Calibração de velocidades cancelada.")
            self.busy = None
            self.busy_stop = None
            self.progress = (0.0, "")
        threading.Thread(target=work, daemon=True).start()

    def calibrate_fov(self):
        cam = self._need_cam()
        if not HAVE_CV2:
            raise StudioError("OpenCV não instalado.")
        v = self.video
        if not (v and v.status == "ao vivo"):
            raise StudioError("Espere o vídeo aparecer.")
        if self.busy:
            raise StudioError("Já há uma calibração em andamento.")
        self.pause_tracking("calibração")
        if self.player:
            self.player.stop()
        self.busy = "fov"
        self.busy_stop = threading.Event()
        kind = self.video_kind
        self.log("Calibrando o campo de visão (2 a 3 minutos)…")

        def prog(frac, msg):
            self.progress = (frac, msg)

        def work():
            try:
                fov = calibrate_fov(cam, v, prog, self.busy_stop, log=self.log)
            except Exception as e:  # noqa
                fov = None
                self.log(f"Erro: {e}")
            if fov:
                measured = fov.latency
                if kind == "ndi" and measured:
                    lat = self._latencies()
                    lat["ndi"] = round(measured, 2)
                    with open(storage.LATENCY_FILE, "w", encoding="utf-8") as f:
                        json.dump({"ndi": lat["ndi"], "rtsp": lat["rtsp"]}, f, indent=2)
                    fov.latency = self.fov.latency if self.fov else None
                self.fov = fov
                fov.save(storage.FOV_FILE)
                if self.tracker:
                    self.tracker.fov = fov
                if measured:
                    self.cfg["video_latency"] = round(measured, 2)
                    self._apply_track_settings()
                    self.log(f"Atraso do vídeo ({(kind or '').upper()}) ajustado para {measured:.2f} s.")
                self.log("Campo de visão calibrado e salvo.")
            else:
                self.log("Calibração do campo de visão não concluída.")
            self.busy = None
            self.busy_stop = None
            self.progress = (0.0, "")
        threading.Thread(target=work, daemon=True).start()

    # ================================================================== rastreio
    def track_settings(self):
        return {"framing": self.cfg.get("framing", "Americano (joelhos)"),
                "auto_zoom": bool(self.cfg.get("auto_zoom", False)),
                "deadzone": float(self.cfg.get("deadzone", 0.08)),
                "gain": float(self.cfg.get("gain", 1.6)),
                "latency": float(self.cfg.get("video_latency", 0.5)),
                "detector": self.cfg.get("detector", "auto"),
                "detector_auto": self.detector_kind()}

    def set_track_settings(self, framing=None, auto_zoom=None, deadzone=None, gain=None, latency=None,
                           detector=None):
        if detector is not None:
            if detector not in ("auto", "leve", "preciso"):
                raise StudioError("Detector inválido.")
            if detector != self.cfg.get("detector", "auto"):
                self.cfg["detector"] = detector
                if self.tracker:
                    # troca o detector: recarrega o rastreio (fica pausado)
                    self.tracker.stop()
                    self.tracker = None
                    self.save_cfg()
                    self.ensure_tracker()
        if framing is not None:
            if framing not in FRAMINGS:
                raise StudioError("Enquadramento inválido.")
            self.cfg["framing"] = framing
        if auto_zoom is not None:
            self.cfg["auto_zoom"] = bool(auto_zoom)
        if deadzone is not None:
            self.cfg["deadzone"] = round(max(0.02, min(0.3, float(deadzone))), 3)
        if gain is not None:
            self.cfg["gain"] = round(max(0.3, min(4.0, float(gain))), 2)
        if latency is not None:
            self.cfg["video_latency"] = round(max(0.0, min(2.0, float(latency))), 2)
        self._apply_track_settings()
        self.save_cfg()

    def _apply_track_settings(self):
        tr = self.tracker
        if not tr:
            return
        ts = self.track_settings()
        s = tr.s
        s.framing = ts["framing"]
        was_auto = s.auto_zoom
        s.auto_zoom = ts["auto_zoom"]
        s.deadzone_x = ts["deadzone"]
        s.deadzone_y = ts["deadzone"] * 1.25
        s.gain = ts["gain"]
        s.video_latency = ts["latency"]
        if was_auto and not s.auto_zoom and self.cam:
            try:
                self.cam.zoom(0, 0, force=True)
            except Exception:
                pass

    def detector_kind(self):
        """"leve" (NanoDet) ou "preciso" (YOLOX-S). No automático, o leve é usado em processadores
        sem AVX2 (como o do servidor), onde o YOLOX-S fazia menos de 1 quadro por segundo."""
        k = self.cfg.get("detector", "auto")
        if k in ("leve", "preciso"):
            return k
        return "preciso" if _cpu_has_avx2() else "leve"

    def _make_detector(self):
        from . import detector as d
        threads = int(self.cfg.get("detector_threads", 3))
        if self.detector_kind() == "leve":
            path = d.ensure_model_nanodet(storage.MODELS_DIR, log=self.log)
            self.log("Detector leve (NanoDet), próprio para o processador do servidor.")
            return d.NanoDetDetector(path, threads=threads)
        path = d.ensure_model(storage.MODELS_DIR, log=self.log)
        self.log("Detector preciso (YOLOX-S).")
        return d.PersonDetector(path, threads=threads)

    def ensure_tracker(self, then=None):
        """Carrega o detector de pessoas (baixa o modelo na 1ª vez) numa thread."""
        if not HAVE_CV2:
            raise StudioError("OpenCV não instalado.")
        if self.tracker:
            if then:
                then()
            return
        if self.cam and self.video is None and self.video_paused:
            self.video_paused = False
            self.start_video()
        if not (self.cam and self.video):
            raise StudioError("Conecte a câmera (com o vídeo aparecendo) primeiro.")
        with self.lock:
            if self.track_starting:
                return
            self.track_starting = True
        self.log("Carregando o detector de pessoas…")

        def work():
            try:
                det = self._make_detector()
                tr = Tracker(self.cam, self.video, det, self.cal, self.fov, TrackSettings(), log=self.log)
                tr.log_path = os.path.join(storage.BASE, "rastreio_log.csv")
            except Exception as e:  # noqa
                self.log(f"Não foi possível iniciar o rastreio: {e}")
                self.track_starting = False
                return
            self.tracker = tr
            self._apply_track_settings()
            tr.start()
            self.track_starting = False
            self.log("Detector de pessoas pronto.")
            if not (self.fov and self.fov.calibrated):
                self.log("Dica: rode 'Calibrar campo de visão' uma vez. Deixa o rastreio e o clique-para-apontar precisos.")
            if then:
                try:
                    then()
                except Exception as e:  # noqa
                    self.log(f"Erro: {e}")
        threading.Thread(target=work, daemon=True).start()

    def set_detection(self, on):
        """Liga/desliga o detector (mostrar pessoas). Desligado, não gasta processador."""
        if on:
            self.ensure_tracker(lambda: self.log("Detecção ligada: as pessoas aparecem marcadas no preview."))
        elif self.tracker:
            self.tracker.stop()
            self.tracker = None
            self.log("Detector de pessoas desligado.")

    def set_following(self, on):
        if not on:
            self.pause_tracking()
            self.log("Rastreio pausado.")
            return
        if self.busy:
            raise StudioError("Espere a calibração terminar.")

        def go():
            if self.player:
                self.player.stop_event.set()
            self.tracker.set_following(True)
            self.log("Rastreio ligado. Clique numa pessoa no preview para escolher quem seguir.")
        self.ensure_tracker(go)

    def toggle_follow(self):
        self.set_following(not (self.tracker and self.tracker.following))

    def pause_tracking(self, reason=""):
        tr = self.tracker
        if tr and tr.following:
            tr.set_following(False)
            if reason:
                self.log(f"Rastreio pausado ({reason}).")

    def release_target(self):
        if self.tracker:
            self.tracker.release_target()
            self.log("Alvo solto. Clique em outra pessoa, ou o rastreio escolhe a mais próxima do centro.")

    def click(self, x, y):
        """Clique no preview (x, y de 0 a 1): trava numa pessoa ou aponta a câmera para o ponto."""
        cam = self._need_cam()
        x, y = float(x), float(y)
        if not (0 <= x <= 1 and 0 <= y <= 1):
            return
        tr = self.tracker
        if tr and tr.lock_at(x, y):
            self.log("Travado na pessoa selecionada.")
            if not tr.following:
                self.set_following(True)
            return
        if tr and tr.following:
            self.log("Nenhuma pessoa nesse ponto.")
            return
        st = cam.get_state()
        pw, th = self.fov.at(st.zoom) if self.fov else (920, 518)
        pan = st.pan + (x - 0.5) * pw
        tilt = st.tilt - (y - 0.5) * th
        if self.player and self.player.playing:
            self.player.stop()
        cam.goto(round(pan), round(tilt), None, pan_speed=10, tilt_speed=8)

    # ================================================================== imagem
    def _img(self):
        cam = self._need_cam()
        from .image import ImageControl
        if self.img_ctl is None or self.img_ctl.v is not cam.visca:
            self.img_ctl = ImageControl(cam.visca)
        return self.img_ctl

    def image_state(self, reread=False):
        from .image import PARAMS
        with self.img_lock:
            ic = self._img()
            if reread or not ic.supported:
                ic.read_all()
            params = []
            for p in PARAMS:
                params.append({"key": p.key, "label": p.label, "kind": p.kind, "group": p.group,
                               "lo": p.lo, "hi": p.hi, "neutral": p.neutral,
                               "options": [[v, l] for v, l in p.options],
                               "supported": bool(ic.supported.get(p.key)),
                               "enabled": ic.enabled(p.key),
                               "value": ic.values.get(p.key)})
            return {"params": params, "presets": self.image_presets()}

    def image_set(self, key, value):
        from .image import BY_KEY
        if key not in BY_KEY:
            raise StudioError("Ajuste desconhecido.")
        with self.img_lock:
            ic = self._img()
            ic.set(key, value)
            if BY_KEY[key].kind in ("mode", "onoff"):
                # trocar de modo muda o que a câmera aceita e os valores atuais
                ic.read_all()
        return self.image_state()

    def image_wb_one_push(self):
        with self.img_lock:
            self._img().wb_one_push()

    def image_presets(self):
        from .image import load_image_presets
        try:
            return load_image_presets(storage.IMAGE_PRESETS_FILE)
        except Exception:
            return []

    def image_preset_save(self, name):
        from .image import save_image_presets
        name = (name or "").strip()
        if not name:
            raise StudioError("Dê um nome ao preset de imagem.")
        with self.img_lock:
            ic = self._img()
            if not ic.supported:
                ic.read_all()
            vals = ic.snapshot()
        presets = [p for p in self.image_presets() if p.get("name") != name]
        presets.append({"name": name[:80], "values": vals})
        save_image_presets(storage.IMAGE_PRESETS_FILE, presets)
        self.log(f"Preset de imagem '{name}' salvo.")
        return self.image_state()

    def image_preset_apply(self, name):
        p = next((p for p in self.image_presets() if p.get("name") == name), None)
        if not p:
            raise StudioError("Preset de imagem não encontrado.")
        with self.img_lock:
            ic = self._img()
            if not ic.supported:
                ic.read_all()
            done, failed = ic.apply(p.get("values", {}))
            ic.read_all()
        self.log(f"Preset de imagem '{name}' aplicado" + (f" ({len(failed)} ajuste(s) recusados)." if failed else "."))
        return self.image_state()

    def image_preset_delete(self, name):
        from .image import save_image_presets
        presets = [p for p in self.image_presets() if p.get("name") != name]
        save_image_presets(storage.IMAGE_PRESETS_FILE, presets)
        return self.image_presets()

    # ================================================================== controle de videogame
    def pad_config(self):
        data = {}
        if os.path.exists(storage.GAMEPAD_FILE):
            try:
                with open(storage.GAMEPAD_FILE, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        from .gamepad import DEFAULT_SETTINGS
        sens = dict(DEFAULT_SETTINGS)
        sens.update(data.get("sensibilidade", {}))
        mapping = json.loads(json.dumps(WEB_PAD_DEFAULT))
        mapping.update(data.get("navegador", {}))
        return {"settings": sens, "mapping": mapping, "actions": PAD_ACTIONS}

    def save_pad_config(self, settings=None, mapping=None):
        from .gamepad import save_settings
        if settings is not None:
            clean = {"deadzone": max(0.0, min(0.6, float(settings.get("deadzone", 0.15)))),
                     "expo": max(1.0, min(3.5, float(settings.get("expo", 1.8)))),
                     "max_pt": max(0.05, min(1.0, float(settings.get("max_pt", 1.0)))),
                     "max_zoom": max(0.05, min(1.0, float(settings.get("max_zoom", 1.0)))),
                     "invert_tilt": bool(settings.get("invert_tilt", False))}
            save_settings(storage.GAMEPAD_FILE, clean)
        if mapping is not None:
            data = {}
            if os.path.exists(storage.GAMEPAD_FILE):
                with open(storage.GAMEPAD_FILE, encoding="utf-8") as f:
                    data = json.load(f)
            data["navegador"] = mapping
            with open(storage.GAMEPAD_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        return self.pad_config()

    def pad_action(self, action):
        """Botão do controle (configurável) apertado no navegador."""
        acts = {"stop": self.stop_all, "follow": self.toggle_follow, "record": self.record_toggle,
                "focus": self.focus_one_push, "home": self.home, "release": self.release_target}
        for i in range(4):
            acts[f"preset{i + 1}"] = (lambda i=i: self.play_index(i))
        fn = acts.get(action)
        if fn is None:
            raise StudioError("Ação desconhecida.")
        fn()

    # ================================================================== importar dados do PC
    IMPORTABLE = ("calibracao.json", "campo_de_visao.json", "atraso.json", "presets.json",
                  "presets_imagem.json", "controle.json")

    def import_files(self, files):
        """files: {nome: bytes} vindos da pasta "dados" do programa do PC. Guarda uma cópia do
        que existia (.antes-da-importacao) e recarrega calibrações e presets na hora."""
        done, skipped = [], []
        for name, data in files.items():
            base = os.path.basename(name)
            if base not in self.IMPORTABLE:
                skipped.append(base)
                continue
            try:
                obj = json.loads(data.decode("utf-8-sig"))
            except Exception:
                raise StudioError(f"{base}: o arquivo não é um JSON válido.")
            path = os.path.join(storage.BASE, base)
            if base == "controle.json" and os.path.exists(path):
                # mantém a configuração do controle no navegador; traz o resto do PC
                try:
                    with open(path, encoding="utf-8") as f:
                        old = json.load(f)
                    if "navegador" in old:
                        obj["navegador"] = old["navegador"]
                except Exception:
                    pass
            if os.path.exists(path):
                os.replace(path, path + ".antes-da-importacao")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(obj, f, indent=2, ensure_ascii=False)
            done.append(base)
        # recarrega
        self.cal = Calibration.load(storage.CALIB_FILE)
        if self.player:
            self.player.cal = self.cal
        if HAVE_CV2:
            self.fov = FovModel.load(storage.FOV_FILE)
        if self.tracker:
            self.tracker.cal = self.cal
            self.tracker.fov = self.fov
        self.presets = storage.load_presets()
        with self.lock:
            self.presets_ver += 1
        if self.video_kind:
            self.cfg["video_latency"] = round(self._latencies().get(self.video_kind, 0.5), 2)
            self._apply_track_settings()
            self.save_cfg()
        if done:
            self.log("Importado do PC: " + ", ".join(done) + ".")
        if skipped:
            self.log("Ignorado (não é um arquivo de dados do PTZ Studio): " + ", ".join(skipped) + ".")
        return {"importados": done, "ignorados": skipped,
                "calibrated": self.cal.calibrated, "fov_calibrated": bool(self.fov and self.fov.calibrated)}

    # ================================================================== estado para o navegador
    def snapshot(self):
        cam = self.cam
        st = cam.get_state() if cam else None
        v = self.video
        tr = self.tracker
        video = None
        if v is not None:
            video = {"status": v.status, "kind": self.video_kind, "fps": round(v.fps or 0, 1),
                     "size": list(v.frame_size), "buffer_ms": int(getattr(v, "buffer_s", 0) * 1000)
                     if hasattr(v, "display_frame") else 0}
        track = {"loaded": tr is not None, "starting": self.track_starting,
                 "following": bool(tr and tr.following), "info": ""}
        if tr is not None:
            n = len(tr.detections)
            if tr.following:
                track["info"] = f"{tr.status} · detector {tr.det_fps:.1f} fps · {n} pessoa(s)"
            else:
                track["info"] = f"pausado · {n} pessoa(s) na imagem · detector {tr.det_fps:.1f} fps"
        rec = self.recorder
        return {
            "connected": cam is not None,
            "connecting": self.connecting,
            "cam_ok": bool(cam and cam.connected),
            "host": cam.host if cam else self.cfg.get("host"),
            "port": cam.port if cam else self.cfg.get("port"),
            "sim": bool(cam and cam.host == "127.0.0.1"),
            "pos": {"pan": st.pan, "tilt": st.tilt, "zoom": st.zoom} if st and st.ok else None,
            "video": video,
            "playing": bool(self.player and self.player.playing),
            "playing_name": self.playing_name,
            "recording": bool(rec and rec.recording),
            "recording_s": round(time.monotonic() - self.record_t0, 1) if rec and rec.recording else 0,
            "busy": self.busy,
            "progress": {"value": round(self.progress[0], 3), "label": self.progress[1]},
            "calibrated": self.cal.calibrated,
            "fov_calibrated": bool(self.fov and self.fov.calibrated),
            "track": track,
            "track_cfg": self.track_settings(),
            "speeds": {"jog": self.cfg.get("jog_speed", 8), "zoom": self.cfg.get("zoom_speed", 3)},
            "video_cfg": {"source": self.cfg.get("video_source", "Automático"),
                          "buffer_ms": self.cfg.get("preview_buffer_ms", 0),
                          "buffer_auto": self.cfg.get("preview_buffer_auto", False)},
            "presets_ver": self.presets_ver,
            "log_seq": self.log_seq,
        }

    def close(self):
        self._closing = True
        try:
            if self.player:
                self.player.stop()
            if self.tracker:
                self.tracker.stop()
            if self.video:
                self.video.stop()
            if self.cam:
                self.cam.close()
            if self.sim:
                self.sim.stop()
        except Exception:
            pass
