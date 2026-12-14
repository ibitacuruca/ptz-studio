"""
Vídeo da câmera por NDI (NDI|HX3), usando o NDI Runtime já instalado no PC
(vem com as NDI Tools / plugin do OBS). Sem pip: a DLL é chamada via ctypes.

Mesma interface do VideoSource (RTSP): start(), stop(), latest(), frame_size, fps,
status, url. Normalmente tem bem menos atraso que o RTSP.
"""
import collections
import ctypes
import os
import sys
import threading
import time

import numpy as np

try:
    import cv2
except Exception:  # noqa
    cv2 = None


class _Source(ctypes.Structure):
    _fields_ = [("p_ndi_name", ctypes.c_char_p), ("p_url_address", ctypes.c_char_p)]


class _FindCreate(ctypes.Structure):
    _fields_ = [("show_local_sources", ctypes.c_bool), ("p_groups", ctypes.c_char_p),
                ("p_extra_ips", ctypes.c_char_p)]


class _RecvCreate(ctypes.Structure):
    _fields_ = [("source_to_connect_to", _Source), ("color_format", ctypes.c_int),
                ("bandwidth", ctypes.c_int), ("allow_video_fields", ctypes.c_bool),
                ("p_ndi_recv_name", ctypes.c_char_p)]


class _VideoFrame(ctypes.Structure):
    _fields_ = [("xres", ctypes.c_int), ("yres", ctypes.c_int), ("FourCC", ctypes.c_uint32),
                ("frame_rate_N", ctypes.c_int), ("frame_rate_D", ctypes.c_int),
                ("picture_aspect_ratio", ctypes.c_float), ("frame_format_type", ctypes.c_int),
                ("timecode", ctypes.c_int64), ("p_data", ctypes.POINTER(ctypes.c_uint8)),
                ("line_stride_in_bytes", ctypes.c_int), ("p_metadata", ctypes.c_char_p),
                ("timestamp", ctypes.c_int64)]


class _MetadataFrame(ctypes.Structure):
    _fields_ = [("length", ctypes.c_int), ("timecode", ctypes.c_int64), ("p_data", ctypes.c_char_p)]


class _Performance(ctypes.Structure):
    _fields_ = [("video_frames", ctypes.c_int64), ("audio_frames", ctypes.c_int64),
                ("metadata_frames", ctypes.c_int64)]


# Pede ao NDI para decodificar o H.264 da câmera na placa de vídeo (no 5700G, a gráfica
# integrada) em vez do processador. É o que os monitores/controles oficiais fazem.
HWACCEL_ON = b'<ndi_hwaccel enabled="true"/>'

COLOR_BGRX_BGRA = 0
BANDWIDTH_LOWEST = 0      # fluxo leve (proxy), quando a fonte oferece
BANDWIDTH_HIGHEST = 100
FRAME_VIDEO = 1


def hard_exit(code=0):
    """Encerra o processo NA HORA. No Windows, os._exit() ainda avisa as DLLs carregadas,
    e a do NDI pode travar nesse aviso: o processo fica "Não respondendo", invisível,
    ainda conectado à câmera. TerminateProcess não passa por isso."""
    try:
        import sys as _s
        _s.stdout.flush()
        _s.stderr.flush()
    except Exception:
        pass
    if sys.platform.startswith("win"):
        try:
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = ctypes.c_void_p
            k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            k.TerminateProcess(k.GetCurrentProcess(), code)
        except Exception:
            pass
    os._exit(code)


def _find_dll():
    if not sys.platform.startswith("win"):
        return _find_so()
    cands = []
    for var in ("NDI_RUNTIME_DIR_V6", "NDI_RUNTIME_DIR_V5"):
        d = os.environ.get(var)
        if d:
            cands.append(os.path.join(d, "Processing.NDI.Lib.x64.dll"))
    base = r"C:\Program Files\NDI"
    cands += [os.path.join(base, "NDI 6 Runtime", "v6", "Processing.NDI.Lib.x64.dll"),
              os.path.join(base, "NDI 6 Tools", "Runtime", "Processing.NDI.Lib.x64.dll"),
              os.path.join(base, "NDI 5 Runtime", "v5", "Processing.NDI.Lib.x64.dll")]
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def _find_so():
    """Linux (versão servidor): libndi.so.6 do "NDI SDK for Linux". O instalador do servidor
    copia a biblioteca para <programa>/ndi/; NDI_LIB_PATH (arquivo) ou NDI_RUNTIME_DIR_V6
    (pasta) sobrepõem."""
    env = os.environ.get("NDI_LIB_PATH")
    if env and os.path.exists(env):
        return env
    dirs = []
    for var in ("NDI_RUNTIME_DIR_V6", "NDI_RUNTIME_DIR_V5"):
        if os.environ.get(var):
            dirs.append(os.environ[var])
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dirs += [os.path.join(here, "ndi"), "/usr/local/lib", "/usr/lib", "/usr/lib/x86_64-linux-gnu",
             "/usr/local/lib/x86_64-linux-gnu"]
    for d in dirs:
        for name in ("libndi.so.6", "libndi.so.5", "libndi.so"):
            c = os.path.join(d, name)
            if os.path.exists(c):
                return c
    return None


class NDILib:
    _inst = None

    @classmethod
    def get(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self):
        path = _find_dll()
        if not path:
            raise OSError("NDI Runtime não encontrado" if sys.platform.startswith("win")
                          else "biblioteca NDI (libndi.so) não encontrada")
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(os.path.dirname(path))
        L = ctypes.CDLL(path)
        L.NDIlib_initialize.restype = ctypes.c_bool
        L.NDIlib_find_create_v2.restype = ctypes.c_void_p
        L.NDIlib_find_create_v2.argtypes = [ctypes.POINTER(_FindCreate)]
        L.NDIlib_find_wait_for_sources.restype = ctypes.c_bool
        L.NDIlib_find_wait_for_sources.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        L.NDIlib_find_get_current_sources.restype = ctypes.POINTER(_Source)
        L.NDIlib_find_get_current_sources.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        L.NDIlib_find_destroy.argtypes = [ctypes.c_void_p]
        L.NDIlib_recv_create_v3.restype = ctypes.c_void_p
        L.NDIlib_recv_create_v3.argtypes = [ctypes.POINTER(_RecvCreate)]
        L.NDIlib_recv_capture_v2.restype = ctypes.c_int
        L.NDIlib_recv_capture_v2.argtypes = [ctypes.c_void_p, ctypes.POINTER(_VideoFrame),
                                             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        L.NDIlib_recv_free_video_v2.argtypes = [ctypes.c_void_p, ctypes.POINTER(_VideoFrame)]
        L.NDIlib_recv_destroy.argtypes = [ctypes.c_void_p]
        L.NDIlib_recv_send_metadata.restype = ctypes.c_bool
        L.NDIlib_recv_send_metadata.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MetadataFrame)]
        L.NDIlib_recv_get_performance.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Performance),
                                                  ctypes.POINTER(_Performance)]
        if not L.NDIlib_initialize():
            raise OSError("NDI não inicializou (processador sem suporte?)")
        self.L = L
        self.path = path
        self.urls = {}       # nome da fonte -> endereço (ip:porta) visto na última procura

    def find_sources(self, wait_s=3.0, extra_ips=None):
        fc = _FindCreate(True, None, extra_ips.encode() if extra_ips else None)
        finder = self.L.NDIlib_find_create_v2(ctypes.byref(fc))
        names = []
        try:
            end = time.monotonic() + wait_s
            while time.monotonic() < end:
                self.L.NDIlib_find_wait_for_sources(finder, 500)
                n = ctypes.c_uint32(0)
                srcs = self.L.NDIlib_find_get_current_sources(finder, ctypes.byref(n))
                names = [(srcs[i].p_ndi_name or b"").decode("utf-8", "replace") for i in range(n.value)]
                for i in range(n.value):
                    if srcs[i].p_url_address:
                        self.urls[names[i]] = srcs[i].p_url_address.decode("utf-8", "replace")
                if names and time.monotonic() > end - wait_s / 2:
                    break
        finally:
            self.L.NDIlib_find_destroy(finder)
        return names


def pick_camera_source(names, host=None):
    """Escolhe a fonte NDI da câmera (NEOiD/Telycam), ou a que contém o IP."""
    if host:
        for n in names:
            if host in n:
                return n
    for key in ("NEOID", "NEOiD", "TELYCAM", "PTZ", "NDI 4K", "AC30"):
        for n in names:
            if key.lower() in n.lower():
                return n
    return None


class NDISource:
    """Recebe o vídeo NDI numa thread e guarda só o quadro mais recente."""

    def __init__(self, name=None, host=None, log=None, max_width=960, bandwidth=BANDWIDTH_LOWEST,
                 hw_accel=True, color_format=COLOR_BGRX_BGRA):
        self.hw_accel = hw_accel
        self.color_format = color_format
        self.frames_total = 0         # contadores do próprio NDI (quadros recebidos / descartados)
        self.frames_dropped = 0
        self.name = name
        self.host = host
        self.log = log or (lambda m: None)
        self.max_width = max_width
        self.bandwidth = bandwidth
        self.frame = None
        self.frame_ts = 0.0
        self.frame_size = (0, 0)
        self.fps = 0.0
        self.running = False
        self.status = "parado"
        self.not_found = False        # True enquanto a câmera não aparece na rede NDI
        self.transport = "ndi"
        self.jitter_ms = 0.0          # quanto os quadros estão chegando fora de ritmo (média)
        self.trace = None             # lista (chegada, horário da câmera) para diagnóstico
        # buffer do PREVIEW: mostra os quadros no ritmo em que a câmera os gerou, com um
        # pequeno atraso fixo; absorve rajadas na rede e engasgos do próprio programa.
        # O rastreio não usa o buffer (usa latest(), o quadro mais novo).
        self.buffer_s = 0.10
        # buffer automático: mede as "rajadas" da câmera (quanto cada quadro chega atrasado em
        # relação ao ritmo em que foi filmado) e usa um buffer só do tamanho necessário.
        # Esta câmera entrega o NDI|HX aos trancos (pausas de ~0,3 s), embora filme certinho.
        self.buffer_auto = False
        self.buffer_max_s = 0.5
        self._jit_hist = collections.deque()
        self._buf = collections.deque()
        self._shown = (None, 0.0)

    @property
    def url(self):
        return f"NDI: {self.name}" if self.name else "NDI"

    def start(self):
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()
        return True

    def stop(self):
        self.running = False

    def latest(self):
        return self.frame, self.frame_ts

    def display_frame(self):
        """Quadro para o PREVIEW: o mais novo cujo horário ideal + buffer já passou."""
        if self.buffer_s <= 0:
            return self.latest()
        now = time.monotonic()
        pick = None
        while self._buf and self._buf[0][0] + self.buffer_s <= now:
            pick = self._buf.popleft()
        if pick is not None:
            self._shown = (pick[1], pick[2])
        elif self._buf and now - self._shown[1] > self.buffer_s + 0.5:
            self._shown = (self._buf[-1][1], self._buf[-1][2])   # relógio desalinhado: não congela
        return self._shown

    def _auto_buffer(self, now, jit):
        """Buffer = maior atraso de rajada dos últimos 20 s + folga. Sobe na hora (para não
        travar) e desce devagar (para não ficar mudando o atraso do preview)."""
        jh = self._jit_hist
        jh.append((now, jit))
        while jh and now - jh[0][0] > 20.0:
            jh.popleft()
        if len(jh) < 30:
            return
        need = min(self.buffer_max_s, max(j for _, j in jh) + 0.04)
        if need > self.buffer_s:
            self.buffer_s = need
        else:
            self.buffer_s = max(need, self.buffer_s - 0.0005)   # ~15 ms por segundo a 30 q/s

    def _loop(self):
        try:
            lib = NDILib.get()
        except Exception as e:
            self.status = f"NDI indisponível: {e}"
            self.running = False
            return
        L = lib.L
        tries = 0
        while self.running:
            if not self.name:
                self.status = "procurando a câmera no NDI…"
                names = lib.find_sources(4.0, extra_ips=self.host)
                self.name = pick_camera_source(names, self.host)
                if not self.name:
                    # não desiste: a câmera pode estar ligando ou a rede pode ter piscado
                    self.not_found = True
                    if tries == 0:
                        self.log("NDI: câmera não encontrada. Fontes vistas: " + (", ".join(names) or "nenhuma")
                                 + ". Tentando de novo a cada 5 s.")
                    tries += 1
                    self.status = "câmera não encontrada no NDI — tentando de novo"
                    for _ in range(10):
                        if not self.running:
                            break
                        time.sleep(0.5)
                    continue
                self.not_found = False
                self.log(f"NDI: usando a fonte '{self.name}'.")
            if self.name not in lib.urls and not sys.platform.startswith("win"):
                # no Linux, sem o avahi achar a câmera, o NDI não conecta só pelo nome:
                # uma procura rápida (que pergunta direto ao IP da câmera) traz o endereço
                try:
                    lib.find_sources(3.0, extra_ips=self.host)
                except Exception:
                    pass
            url = lib.urls.get(self.name)
            rc = _RecvCreate(_Source(self.name.encode("utf-8"), url.encode() if url else None), self.color_format,
                             self.bandwidth, False, b"PTZ Studio")
            recv = L.NDIlib_recv_create_v3(ctypes.byref(rc))
            if not recv:
                self.status = "falha ao abrir o NDI"
                time.sleep(2)
                continue
            if self.hw_accel:
                md = _MetadataFrame(len(HWACCEL_ON), 0, HWACCEL_ON)
                try:
                    L.NDIlib_recv_send_metadata(recv, ctypes.byref(md))
                except Exception:
                    pass
            perf_t = time.monotonic()
            self.status = "conectando ao NDI…"
            n, t0 = 0, time.monotonic()
            last_ok = time.monotonic()
            vf = _VideoFrame()
            # "des-rajada": o NDI|HX desta câmera entrega quadros em rajadas. O horário em que a
            # câmera gerou cada quadro (timestamp do NDI) permite saber o instante em que ele
            # TERIA chegado sem a rajada; é esse instante que o rastreio usa.
            hist = collections.deque()
            mean_j = 0.0
            try:
                while self.running:
                    ft = L.NDIlib_recv_capture_v2(recv, ctypes.byref(vf), None, None, 500)
                    if ft != FRAME_VIDEO:
                        if time.monotonic() - last_ok > 5:
                            self.status = "sem vídeo NDI — reconectando"
                            if n == 0 and self.frame is None:
                                # nunca chegou vídeo com o nome salvo: a câmera pode ter mudado de
                                # nome; procura de novo na próxima volta
                                self.name = None
                            break
                        continue
                    last_ok = time.monotonic()
                    try:
                        w, h, stride = vf.xres, vf.yres, vf.line_stride_in_bytes
                        buf = np.ctypeslib.as_array(vf.p_data, shape=(h * stride,))
                        img = buf.reshape(h, stride)[:, : w * 4].reshape(h, w, 4)
                        if w > self.max_width and cv2 is not None:
                            s = self.max_width / w
                            # reduz ANTES de tirar o canal alfa: o OpenCV trabalha bem mais rápido
                            # com a imagem de 4 canais contínua do que com uma "fatia" de 3 canais
                            small = cv2.resize(img, (self.max_width, int(h * s)), interpolation=cv2.INTER_AREA)
                            frame = cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
                        else:
                            frame = img[:, :, :3].copy()
                    finally:
                        L.NDIlib_recv_free_video_v2(recv, ctypes.byref(vf))
                    arrival = time.monotonic()
                    ts = vf.timestamp
                    fts = arrival
                    if self.trace is not None and 0 < ts < 0x7FFFFFFFFFFFFFFF:
                        self.trace.append((arrival, ts * 1e-7))
                    if 0 < ts < 0x7FFFFFFFFFFFFFFF:
                        d = arrival - ts * 1e-7
                        hist.append((arrival, d))
                        while hist and arrival - hist[0][0] > 10.0:
                            hist.popleft()
                        dmin = min(x[1] for x in hist)
                        jit = d - dmin
                        if self.buffer_auto:
                            self._auto_buffer(arrival, jit)
                        if jit < 1.5:
                            mean_j = 0.98 * mean_j + 0.02 * jit
                            fts = arrival - jit + mean_j     # mantém o atraso médio, tira a rajada
                        self.jitter_ms = mean_j * 1000
                    self.frame_size = (w, h)
                    self.frame = frame
                    self.frame_ts = max(fts, self.frame_ts + 1e-4)
                    # horário "ideal" de chegada (sem rajada) para o buffer do preview
                    ideal = (ts * 1e-7 + min(x[1] for x in hist)) if (0 < ts < 0x7FFFFFFFFFFFFFFF and hist) else arrival
                    self._buf.append((ideal, frame, self.frame_ts))
                    while len(self._buf) > 90:
                        self._buf.popleft()
                    self.status = "ao vivo"
                    if arrival - perf_t > 1.0:
                        perf_t = arrival
                        tot, drp = _Performance(), _Performance()
                        try:
                            L.NDIlib_recv_get_performance(recv, ctypes.byref(tot), ctypes.byref(drp))
                            self.frames_total, self.frames_dropped = tot.video_frames, drp.video_frames
                        except Exception:
                            pass
                    n += 1
                    if n >= 15:
                        now = time.monotonic()
                        self.fps = n / (now - t0)
                        n, t0 = 0, now
            finally:
                L.NDIlib_recv_destroy(recv)
        self.status = "parado"
