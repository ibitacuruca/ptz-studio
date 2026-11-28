import json
import os
import sys

from .motion import MotionPreset

def _data_dir():
    """Pasta dos dados (configurações, calibrações, presets, modelo).
    - PTZ_STUDIO_DADOS, se definida;
    - programa instalado (.exe): %LOCALAPPDATA%\\PTZ Studio\\dados (a pasta do programa é só leitura);
    - rodando pelo código-fonte: a pasta dados ao lado do app.py (como sempre foi)."""
    env = os.environ.get("PTZ_STUDIO_DADOS")
    if env:
        return env
    if getattr(sys, "frozen", False):
        root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(root, "PTZ Studio", "dados")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dados")


BASE = _data_dir()
os.makedirs(BASE, exist_ok=True)

PRESETS_FILE = os.path.join(BASE, "presets.json")
CALIB_FILE = os.path.join(BASE, "calibracao.json")
CONFIG_FILE = os.path.join(BASE, "config.json")
FOV_FILE = os.path.join(BASE, "campo_de_visao.json")
MODELS_DIR = os.path.join(BASE, "modelos")
IMAGE_PRESETS_FILE = os.path.join(BASE, "presets_imagem.json")
GAMEPAD_FILE = os.path.join(BASE, "controle.json")
LATENCY_FILE = os.path.join(BASE, "atraso.json")

DEFAULT_CONFIG = {"host": "192.168.10.88", "port": 52381, "mode": "auto", "jog_speed": 8, "zoom_speed": 3}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def save_config(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def load_presets():
    if not os.path.exists(PRESETS_FILE):
        return []
    with open(PRESETS_FILE, encoding="utf-8") as f:
        return [MotionPreset.from_json(d) for d in json.load(f)]


def save_presets(presets):
    tmp = PRESETS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump([p.to_json() for p in presets], f, indent=1, ensure_ascii=False)
    os.replace(tmp, PRESETS_FILE)
