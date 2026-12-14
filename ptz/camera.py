"""
Camera: envolve o cliente VISCA, mantém a posição atual atualizada (thread de
leitura) e evita reenviar comandos de movimento idênticos.
"""
import collections
import threading
import time
from dataclasses import dataclass

from .visca import ViscaIP, ViscaError, detect


@dataclass
class PTZState:
    pan: int = 0
    tilt: int = 0
    zoom: int = 0
    ts: float = 0.0       # instante (monotonic) da medição
    ok: bool = False


class Camera:
    def __init__(self, host: str, port: int = 52381, poll_hz: float = 25.0, mode: str = "auto", log=None):
        self.host, self.port, self.mode, self.log = host, port, mode, log
        self.visca = None
        self.poll_hz = poll_hz
        self.state = PTZState()
        self.history = collections.deque(maxlen=400)   # ~16 s de posições
        self._state_lock = threading.Lock()
        self._listeners = []
        self._running = False
        self._thread = None
        self._last_pt = None
        self._last_zoom = None
        self.connected = False
        self.last_error = ""

    # ------------------------------------------------------------ ciclo de vida
    def _try(self, mode, port):
        v = None
        try:
            v = ViscaIP(self.host, port, mode=mode)
            v.reset_sequence()
            v.get_pan_tilt()
            return v
        except (OSError, ViscaError) as e:
            self.last_error = str(e)
            if v:
                v.close()
            return None

    def connect(self) -> bool:
        """Conecta usando o modo salvo; se falhar (ou modo 'auto'), testa todas
        as variações de VISCA over IP e fica com a que responder."""
        v = None
        if self.mode != "auto":
            v = self._try(self.mode, self.port)
        if v is None:
            if self.log:
                self.log(f"Procurando o protocolo certo em {self.host}…")
            found = detect(self.host, self.port, log=self.log)
            if not found:
                self.last_error = "a câmera não respondeu em nenhuma variação de VISCA over IP"
                self.connected = False
                return False
            self.mode, self.port = found
            v = self._try(self.mode, self.port)
            if v is None:
                return False
        self.visca = v
        self.connected = True
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()
        return True

    def close(self):
        self._running = False
        if self.visca:
            try:
                self.stop_all()
            except Exception:
                pass
            self.visca.close()

    def add_listener(self, fn):
        """fn(PTZState) é chamado a cada nova leitura (na thread de leitura)."""
        self._listeners.append(fn)

    def remove_listener(self, fn):
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _poll_loop(self):
        period = 1.0 / self.poll_hz
        fails = 0
        while self._running:
            t_start = time.monotonic()
            try:
                p, t = self.visca.get_pan_tilt()
                t_mid = (t_start + time.monotonic()) / 2
                z = self.visca.get_zoom()
                st = PTZState(p, t, z, t_mid, True)
                with self._state_lock:
                    self.state = st
                    self.history.append(st)
                fails = 0
                self.connected = True
                for fn in list(self._listeners):
                    try:
                        fn(st)
                    except Exception:
                        pass
            except ViscaError as e:
                fails += 1
                self.last_error = str(e)
                if fails > 10:
                    self.connected = False
            elapsed = time.monotonic() - t_start
            # sempre solta a conexão um instante: sem isso, quando a câmera não responde, as
            # consultas (que esperam até o tempo limite) seguram a conexão sem parar e um
            # comando de PARAR pode demorar a sair
            time.sleep(max(0.01 if fails == 0 else 0.05, period - elapsed))

    def get_state(self) -> PTZState:
        with self._state_lock:
            return self.state

    def state_age(self) -> float:
        """Há quantos segundos foi a última leitura de posição bem-sucedida."""
        st = self.get_state()
        return time.monotonic() - st.ts if st.ok else float("inf")

    def state_at(self, ts: float) -> PTZState:
        """Posição da câmera no instante `ts` (interpolada do histórico)."""
        with self._state_lock:
            hist = list(self.history)
        if not hist:
            return self.get_state()
        if ts <= hist[0].ts:
            return hist[0]
        if ts >= hist[-1].ts:
            return hist[-1]
        for a, b in zip(reversed(hist[:-1]), reversed(hist[1:])):
            if a.ts <= ts <= b.ts:
                f = (ts - a.ts) / (b.ts - a.ts) if b.ts > a.ts else 0
                return PTZState(round(a.pan + f * (b.pan - a.pan)), round(a.tilt + f * (b.tilt - a.tilt)),
                                round(a.zoom + f * (b.zoom - a.zoom)), ts, True)
        return hist[-1]

    def wait_new_state(self, after_ts: float, timeout: float = 0.5) -> PTZState:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.get_state()
            if st.ts > after_ts:
                return st
            time.sleep(0.005)
        return self.get_state()

    # ------------------------------------------------------------ movimento
    def drive(self, pan_dir, tilt_dir, pan_speed, tilt_speed, force=False):
        key = (pan_dir, tilt_dir, pan_speed if pan_dir else 0, tilt_speed if tilt_dir else 0)
        if key == self._last_pt and not force:
            return
        self._last_pt = key
        self.visca.pan_tilt_drive(pan_dir, tilt_dir, pan_speed, tilt_speed)

    def zoom(self, direction, speed, force=False):
        key = (direction, speed if direction else 0)
        if key == self._last_zoom and not force:
            return
        self._last_zoom = key
        self.visca.zoom_drive(direction, speed)

    def stop_all(self):
        self._last_pt = None
        self._last_zoom = None
        self.visca.pan_tilt_stop()
        self.visca.zoom_stop()
        self._last_pt = (0, 0, 0, 0)
        self._last_zoom = (0, 0)

    def goto(self, pan, tilt, zoom=None, pan_speed=None, tilt_speed=None):
        self._last_pt = None
        self._last_zoom = None
        self.visca.pan_tilt_absolute(int(pan), int(tilt), pan_speed, tilt_speed)
        if zoom is not None:
            self.visca.zoom_direct(int(zoom))

    def goto_and_wait(self, pan, tilt, zoom=None, tol_pt=4, tol_z=40, timeout=10.0, stop_event=None):
        self.goto(pan, tilt, zoom)
        end = time.monotonic() + timeout
        stable = 0
        while time.monotonic() < end:
            if stop_event is not None and stop_event.is_set():
                return False
            time.sleep(0.05)
            st = self.get_state()
            ok = abs(st.pan - pan) <= tol_pt and abs(st.tilt - tilt) <= tol_pt
            if zoom is not None:
                ok = ok and abs(st.zoom - zoom) <= tol_z
            stable = stable + 1 if ok else 0
            if stable >= 3:
                return True
        return False

    def focus_once(self, log=None):
        """Botão "Foco: um toque". O comando VISCA de um toque (81 01 04 18 01) não é aceito
        pela NEOiD (responde "erro de sintaxe"). Então: com o foco automático ligado, a câmera já
        foca sozinha; com o foco manual, liga o automático por 2 s e volta para o manual
        (o foco fica onde o automático deixou)."""
        log = log or (lambda m: None)
        try:
            self.visca.focus_one_push()
            return
        except ViscaError:
            pass
        try:
            auto = self.visca.get_focus_auto()
        except ViscaError:
            auto = None
        if auto:
            log("Foco: o foco automático já está ligado (a câmera foca sozinha).")
            return
        log("Foco: focando (2 s)…")
        self.visca.focus_auto(True)
        time.sleep(2.0)
        self.visca.focus_auto(False)
        log("Foco ajustado (foco manual mantido).")

    def home(self):
        self._last_pt = None
        self.visca.home()
