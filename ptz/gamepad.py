"""
Controle de videogame USB no Windows, sem instalar nada (ctypes):

- XInput: controles de Xbox e compatíveis (layout fixo e conhecido).
- WinMM (joystick do Windows): qualquer outro controle USB genérico.
  Cada marca numera eixos e botões de um jeito, por isso existe o assistente
  de configuração, que aprende o controle apertando cada botão.

Estado "cru" do controle: eixos em -1..1 (gatilhos 0..1) e um conjunto de botões
pressionados, com nomes estáveis (A, B, LB, DPAD_UP... no XInput; B1, B2, POV_UP...
no WinMM). O mapeamento (o que cada eixo/botão faz) fica em dados/controle.json.
"""
import ctypes
import json
import os
import sys
from ctypes import wintypes

IS_WINDOWS = sys.platform.startswith("win")


# ---------------------------------------------------------------------- XInput
class _XGamepad(ctypes.Structure):
    _fields_ = [("wButtons", wintypes.WORD), ("bLeftTrigger", ctypes.c_ubyte),
                ("bRightTrigger", ctypes.c_ubyte), ("sThumbLX", ctypes.c_short),
                ("sThumbLY", ctypes.c_short), ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class _XState(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", _XGamepad)]


_XBUTTONS = [(0x0001, "DPAD_UP"), (0x0002, "DPAD_DOWN"), (0x0004, "DPAD_LEFT"), (0x0008, "DPAD_RIGHT"),
             (0x0010, "START"), (0x0020, "BACK"), (0x0040, "LSTICK"), (0x0080, "RSTICK"),
             (0x0100, "LB"), (0x0200, "RB"), (0x1000, "A"), (0x2000, "B"), (0x4000, "X"), (0x8000, "Y")]


class XInputBackend:
    kind = "xinput"

    def __init__(self):
        self.dll = None
        for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                self.dll = ctypes.WinDLL(name)
                break
            except OSError:
                continue
        if self.dll is None:
            raise OSError("XInput não disponível")
        self.index = None
        for i in range(4):
            st = _XState()
            if self.dll.XInputGetState(i, ctypes.byref(st)) == 0:
                self.index = i
                break
        if self.index is None:
            raise OSError("nenhum controle XInput conectado")
        self.name = f"Controle Xbox/XInput #{self.index + 1}"

    def read(self):
        st = _XState()
        if self.dll.XInputGetState(self.index, ctypes.byref(st)) != 0:
            return None
        g = st.Gamepad
        axes = {"LX": g.sThumbLX / 32767.0, "LY": g.sThumbLY / 32767.0,
                "RX": g.sThumbRX / 32767.0, "RY": g.sThumbRY / 32767.0,
                "LT": g.bLeftTrigger / 255.0, "RT": g.bRightTrigger / 255.0}
        buttons = {n for bit, n in _XBUTTONS if g.wButtons & bit}
        return axes, buttons


# ---------------------------------------------------------------------- WinMM
class _JoyInfoEx(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("dwXpos", wintypes.DWORD), ("dwYpos", wintypes.DWORD), ("dwZpos", wintypes.DWORD),
                ("dwRpos", wintypes.DWORD), ("dwUpos", wintypes.DWORD), ("dwVpos", wintypes.DWORD),
                ("dwButtons", wintypes.DWORD), ("dwButtonNumber", wintypes.DWORD), ("dwPOV", wintypes.DWORD),
                ("dwReserved1", wintypes.DWORD), ("dwReserved2", wintypes.DWORD)]


class _JoyCapsW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("szPname", wintypes.WCHAR * 32),
                ("wXmin", wintypes.UINT), ("wXmax", wintypes.UINT), ("wYmin", wintypes.UINT),
                ("wYmax", wintypes.UINT), ("wZmin", wintypes.UINT), ("wZmax", wintypes.UINT),
                ("wNumButtons", wintypes.UINT), ("wPeriodMin", wintypes.UINT), ("wPeriodMax", wintypes.UINT),
                ("wRmin", wintypes.UINT), ("wRmax", wintypes.UINT), ("wUmin", wintypes.UINT),
                ("wUmax", wintypes.UINT), ("wVmin", wintypes.UINT), ("wVmax", wintypes.UINT),
                ("wCaps", wintypes.UINT), ("wMaxAxes", wintypes.UINT), ("wNumAxes", wintypes.UINT),
                ("wMaxButtons", wintypes.UINT), ("szRegKey", wintypes.WCHAR * 32),
                ("szOEMVxD", wintypes.WCHAR * 260)]


JOY_RETURNALL = 0xFF


class WinMMBackend:
    kind = "winmm"

    def __init__(self):
        self.dll = ctypes.WinDLL("winmm")
        self.id = None
        n = self.dll.joyGetNumDevs()
        for i in range(min(n, 16)):
            info = _JoyInfoEx()
            info.dwSize = ctypes.sizeof(_JoyInfoEx)
            info.dwFlags = JOY_RETURNALL
            if self.dll.joyGetPosEx(i, ctypes.byref(info)) == 0:
                self.id = i
                break
        if self.id is None:
            raise OSError("nenhum controle USB encontrado")
        caps = _JoyCapsW()
        self.ranges = {k: (0, 65535) for k in "XYZRUV"}
        self.name = f"Controle USB #{self.id + 1}"
        if self.dll.joyGetDevCapsW(self.id, ctypes.byref(caps), ctypes.sizeof(_JoyCapsW)) == 0:
            self.name = caps.szPname.strip() or self.name
            for k, lo, hi in (("X", caps.wXmin, caps.wXmax), ("Y", caps.wYmin, caps.wYmax),
                              ("Z", caps.wZmin, caps.wZmax), ("R", caps.wRmin, caps.wRmax),
                              ("U", caps.wUmin, caps.wUmax), ("V", caps.wVmin, caps.wVmax)):
                if hi > lo:
                    self.ranges[k] = (lo, hi)

    def read(self):
        info = _JoyInfoEx()
        info.dwSize = ctypes.sizeof(_JoyInfoEx)
        info.dwFlags = JOY_RETURNALL
        if self.dll.joyGetPosEx(self.id, ctypes.byref(info)) != 0:
            return None
        raw = {"X": info.dwXpos, "Y": info.dwYpos, "Z": info.dwZpos,
               "R": info.dwRpos, "U": info.dwUpos, "V": info.dwVpos}
        axes = {}
        for k, v in raw.items():
            lo, hi = self.ranges[k]
            axes[k] = max(-1.0, min(1.0, (v - lo) / (hi - lo) * 2 - 1))
        # no WinMM, Y e R crescem para BAIXO; inverte para "para cima = positivo"
        axes["Y"] = -axes["Y"]
        axes["R"] = -axes["R"]
        buttons = {f"B{i + 1}" for i in range(32) if info.dwButtons & (1 << i)}
        pov = info.dwPOV
        if pov != 0xFFFF and pov <= 36000:
            ang = pov / 100.0
            if ang >= 315 or ang <= 45:
                buttons.add("POV_UP")
            if 45 <= ang <= 135:
                buttons.add("POV_RIGHT")
            if 135 <= ang <= 225:
                buttons.add("POV_DOWN")
            if 225 <= ang <= 315:
                buttons.add("POV_LEFT")
        return axes, buttons


def open_gamepad():
    """Abre o primeiro controle encontrado (XInput primeiro). Retorna None se não houver."""
    if not IS_WINDOWS:
        return None
    for cls in (XInputBackend, WinMMBackend):
        try:
            return cls()
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------- mapeamento
ACTIONS = [
    # (chave, descrição para o assistente, tipo)
    ("pan", "Empurre o direcional ESQUERDO para a DIREITA (pan)", "axis"),
    ("tilt", "Empurre o direcional ESQUERDO para CIMA (tilt)", "axis"),
    ("zoom", "Empurre o eixo de ZOOM para o lado de APROXIMAR (direcional direito para cima ou gatilho direito)", "axis"),
    ("follow", "Aperte o botão para LIGAR/DESLIGAR o rastreio", "button"),
    ("stop", "Aperte o botão para PARAR TUDO", "button"),
    ("record", "Aperte o botão para GRAVAR movimento", "button"),
    ("focus", "Aperte o botão para FOCO (um toque)", "button"),
    ("home", "Aperte o botão para HOME (centro)", "button"),
    ("zoom_in", "Aperte o botão para ZOOM + (opcional)", "button"),
    ("zoom_out", "Aperte o botão para ZOOM − (opcional)", "button"),
    ("preset1", "Aperte o botão para tocar o PRESET 1", "button"),
    ("preset2", "Aperte o botão para tocar o PRESET 2", "button"),
    ("preset3", "Aperte o botão para tocar o PRESET 3", "button"),
    ("preset4", "Aperte o botão para tocar o PRESET 4", "button"),
]

DEFAULT_XINPUT = {
    "pan": {"axis": "LX", "invert": False}, "tilt": {"axis": "LY", "invert": False},
    "zoom": {"axis": "RY", "invert": False}, "zoom_trig_in": "RT", "zoom_trig_out": "LT",
    "follow": "A", "stop": "B", "record": "X", "focus": "Y", "home": "BACK",
    "zoom_in": "RB", "zoom_out": "LB",
    "preset1": "DPAD_UP", "preset2": "DPAD_RIGHT", "preset3": "DPAD_DOWN", "preset4": "DPAD_LEFT",
}
DEFAULT_WINMM = {
    "pan": {"axis": "X", "invert": False}, "tilt": {"axis": "Y", "invert": False},
    "zoom": {"axis": "R", "invert": False},
    "follow": "B1", "stop": "B2", "record": "B3", "focus": "B4", "home": "B9",
    "zoom_in": "B6", "zoom_out": "B5",
    "preset1": "POV_UP", "preset2": "POV_RIGHT", "preset3": "POV_DOWN", "preset4": "POV_LEFT",
}


DEFAULT_SETTINGS = {
    "deadzone": 0.15,      # fração do curso do analógico ignorada no centro
    "expo": 1.8,           # 1 = linear; maior = mais fino perto do centro
    "max_pt": 1.0,         # velocidade máxima de pan/tilt (fração da máxima da câmera)
    "max_zoom": 1.0,       # velocidade máxima de zoom (fração)
    "invert_tilt": False,
}


def load_settings(path):
    st = dict(DEFAULT_SETTINGS)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                st.update(json.load(f).get("sensibilidade", {}))
        except Exception:
            pass
    return st


def save_settings(path, settings):
    data = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data["sensibilidade"] = settings
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def default_mapping(kind):
    return json.loads(json.dumps(DEFAULT_XINPUT if kind == "xinput" else DEFAULT_WINMM))


def load_mapping(path, kind):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if kind in data:
                m = default_mapping(kind)
                m.update(data[kind])
                return m
        except Exception:
            pass
    return default_mapping(kind)


def save_mapping(path, kind, mapping):
    data = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data[kind] = mapping
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------- de eixo para velocidade
def shape(v, deadzone=0.15, expo=1.8):
    """Zona morta + curva: perto do centro é bem fino (movimentos lentos e precisos)."""
    a = abs(v)
    if a < deadzone:
        return 0.0
    a = (a - deadzone) / (1 - deadzone)
    return (a ** expo) * (1 if v > 0 else -1)


def axis_value(axes, spec):
    if not spec or spec.get("axis") not in axes:
        return 0.0
    v = axes[spec["axis"]]
    return -v if spec.get("invert") else v
