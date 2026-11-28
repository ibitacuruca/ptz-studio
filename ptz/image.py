"""
Ajustes de imagem da câmera (exposição, ganho, balanço de branco, nitidez...)
pelo VISCA padrão Sony, e presets de imagem salvos em disco.

Cada ajuste é lido da câmera antes de ser mostrado: o que ela não responder
fica desativado na interface (cada modelo aceita um conjunto diferente).
"""
import json
import os
from dataclasses import dataclass, field

from .visca import ViscaError, from_nibbles, to_nibbles


@dataclass
class Param:
    key: str
    label: str
    kind: str              # "mode" | "value" | "onoff" | "byte"
    code: int              # byte do comando VISCA (81 01 04 <code> …) e da consulta (81 09 04 <code>)
    group: str
    lo: int = 0
    hi: int = 0
    options: list = field(default_factory=list)   # [(valor, rótulo)] para "mode"
    neutral: int = None    # valor "zero" (ex.: compensação de exposição)


AE_AUTO, AE_MANUAL, AE_SHUTTER, AE_IRIS, AE_BRIGHT = 0x00, 0x03, 0x0A, 0x0B, 0x0D
WB_MANUAL = 0x05

PARAMS = [
    Param("ae_mode", "Modo de exposição", "mode", 0x39, "Exposição",
          options=[(AE_AUTO, "Automático"), (AE_MANUAL, "Manual"), (AE_SHUTTER, "Prioridade de obturador"),
                   (AE_IRIS, "Prioridade de íris"), (AE_BRIGHT, "Brilho")]),
    Param("shutter", "Obturador", "value", 0x4A, "Exposição", 0, 0x15),
    Param("iris", "Íris", "value", 0x4B, "Exposição", 0, 0x11),
    Param("gain", "Ganho", "value", 0x4C, "Exposição", 0, 0x0F),
    Param("bright", "Brilho", "value", 0x4D, "Exposição", 0, 0x17),
    Param("expcomp_on", "Compensação de exposição", "onoff", 0x3E, "Exposição"),
    Param("expcomp", "Compensação (−/+)", "value", 0x4E, "Exposição", 0, 0x0E, neutral=7),
    Param("backlight", "Compensação de contraluz", "onoff", 0x33, "Exposição"),
    Param("wb_mode", "Modo de balanço de branco", "mode", 0x35, "Balanço de branco",
          options=[(0x00, "Automático"), (0x01, "Interno (3200 K)"), (0x02, "Externo (5600 K)"),
                   (0x03, "Um toque"), (0x04, "Automático contínuo (ATW)"), (WB_MANUAL, "Manual")]),
    Param("rgain", "Ganho de vermelho", "value", 0x43, "Balanço de branco", 0, 0xFF),
    Param("bgain", "Ganho de azul", "value", 0x44, "Balanço de branco", 0, 0xFF),
    Param("aperture", "Nitidez", "value", 0x42, "Imagem", 0, 0x0F),
    Param("saturation", "Saturação (cor)", "value", 0x49, "Imagem", 0, 0x0E),
    Param("nr2d", "Redução de ruído", "byte", 0x53, "Imagem", 0, 5),
]
BY_KEY = {p.key: p for p in PARAMS}

# o que cada modo de exposição deixa ajustar à mão
AE_ENABLES = {
    AE_AUTO: set(),
    AE_MANUAL: {"shutter", "iris", "gain"},
    AE_SHUTTER: {"shutter"},
    AE_IRIS: {"iris"},
    AE_BRIGHT: {"bright"},
}
# ordem de aplicação de um preset: modos primeiro, depois valores
APPLY_ORDER = ["ae_mode", "wb_mode", "expcomp_on", "backlight", "shutter", "iris", "gain", "bright",
               "expcomp", "rgain", "bgain", "aperture", "saturation", "nr2d"]


class ImageControl:
    def __init__(self, visca):
        self.v = visca
        self.supported = {}      # key -> bool
        self.values = {}         # key -> valor atual

    # -------------------------------------------------------------- leitura
    def read(self, p: Param):
        q = bytes([0x81, 0x09, 0x04, p.code, 0xFF])
        if p.kind in ("value",):
            r = self.v.inquiry(q, reply_len=7)
            return from_nibbles(r[2:6])
        r = self.v.inquiry(q, reply_len=4)
        if p.kind == "onoff":
            return 1 if r[2] == 0x02 else 0
        return r[2]

    def read_all(self):
        for p in PARAMS:
            try:
                val = self.read(p)
                self.supported[p.key] = True
                self.values[p.key] = val
                if p.kind in ("value", "byte") and val > p.hi:
                    p.hi = val            # a câmera usa uma faixa maior que a padrão
            except ViscaError:
                self.supported[p.key] = False
        return self.values

    # -------------------------------------------------------------- escrita
    def set(self, key, value):
        p = BY_KEY[key]
        value = int(value)
        if p.kind == "value":
            value = max(p.lo, min(p.hi, value))
            msg = bytes([0x81, 0x01, 0x04, p.code]) + to_nibbles(value) + b"\xFF"
        elif p.kind == "onoff":
            msg = bytes([0x81, 0x01, 0x04, p.code, 0x02 if value else 0x03, 0xFF])
        else:  # mode, byte
            if p.kind == "byte":
                value = max(p.lo, min(p.hi, value))
            msg = bytes([0x81, 0x01, 0x04, p.code, value & 0x7F, 0xFF])
        self.v.command(msg)
        self.values[key] = value

    def wb_one_push(self):
        self.v.command(bytes([0x81, 0x01, 0x04, 0x10, 0x05, 0xFF]))

    def enabled(self, key):
        """O ajuste faz efeito no modo atual?"""
        if not self.supported.get(key):
            return False
        ae = self.values.get("ae_mode", AE_AUTO)
        if key in ("shutter", "iris", "gain", "bright"):
            return key in AE_ENABLES.get(ae, set())
        if key in ("rgain", "bgain"):
            return self.values.get("wb_mode") == WB_MANUAL
        if key == "expcomp":
            return bool(self.values.get("expcomp_on"))
        return True

    # -------------------------------------------------------------- presets
    def snapshot(self):
        return {k: v for k, v in self.values.items() if self.supported.get(k)}

    def apply(self, values):
        done, failed = [], []
        for key in APPLY_ORDER:
            if key in values and self.supported.get(key, True):
                try:
                    self.set(key, values[key])
                    done.append(key)
                except ViscaError:
                    failed.append(key)
        return done, failed


def load_image_presets(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_image_presets(path, presets):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(presets, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
