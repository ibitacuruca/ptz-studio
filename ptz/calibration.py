"""
Calibração de velocidades.

O VISCA só aceita velocidades em degraus (pan 1..24, tilt 1..20, zoom 0..7) e
cada câmera converte isso em graus/s de um jeito próprio (normalmente não
linear). A calibração mede quantas "unidades de posição por segundo" cada degrau
produz. Com essa tabela, o player escolhe o degrau certo para seguir uma
trajetória — e alterna entre dois degraus vizinhos ("dithering") para obter
velocidades intermediárias, o que suaviza muito os movimentos lentos.
"""
import json
import os
import time
from dataclasses import dataclass, field


@dataclass
class AxisTable:
    min_level: int
    max_level: int
    speeds: dict = field(default_factory=dict)   # level -> unidades/s (positivo)

    def speed(self, level: int) -> float:
        if level in self.speeds:
            return self.speeds[level]
        # interpola entre níveis medidos
        known = sorted(self.speeds)
        if not known:
            return float(level)
        if level <= known[0]:
            return self.speeds[known[0]] * level / max(known[0], 1e-9) if known[0] else self.speeds[known[0]]
        if level >= known[-1]:
            return self.speeds[known[-1]]
        for a, b in zip(known, known[1:]):
            if a <= level <= b:
                f = (level - a) / (b - a)
                return self.speeds[a] + f * (self.speeds[b] - self.speeds[a])
        return self.speeds[known[-1]]

    def full(self):
        return [(lv, self.speed(lv)) for lv in range(self.min_level, self.max_level + 1)]

    def max_speed(self):
        return self.speed(self.max_level)


class SpeedMapper:
    """Converte uma velocidade desejada (unidades/s, com sinal) em (direção, nível).
    Usa modulação sigma-delta entre níveis vizinhos para velocidades intermediárias."""

    def __init__(self, table: AxisTable, dither: bool = True, deadband: float = None, zero_pwm: bool = True):
        self.table = table
        self.zero_pwm = zero_pwm
        self.levels = table.full()
        self.dither = dither
        self.acc = 0.0
        slowest = self.levels[0][1]
        self.deadband = deadband if deadband is not None else slowest * 0.35

    def reset(self):
        self.acc = 0.0

    def choose(self, v: float):
        sign = 1 if v > 0 else -1
        a = abs(v)
        if a < self.deadband:
            self.acc = 0.0
            return 0, self.levels[0][0]
        lv = self.levels
        if a <= lv[0][1]:
            if not self.zero_pwm:
                # sem liga-desliga: abaixo de 60% da velocidade mínima fica parado, senão usa a mínima
                return (sign, lv[0][0]) if a >= 0.6 * lv[0][1] else (0, lv[0][0])
            if not self.dither:
                return sign, lv[0][0]
            # entre parado (0) e o nível mais lento: PWM
            frac = a / lv[0][1]
            self.acc += frac
            if self.acc >= 1.0:
                self.acc -= 1.0
                return sign, lv[0][0]
            return 0, lv[0][0]
        if a >= lv[-1][1]:
            return sign, lv[-1][0]
        for (l1, s1), (l2, s2) in zip(lv, lv[1:]):
            if s1 <= a <= s2:
                if not self.dither or s2 == s1:
                    return sign, (l1 if a - s1 < s2 - a else l2)
                frac = (a - s1) / (s2 - s1)
                self.acc += frac
                if self.acc >= 1.0:
                    self.acc -= 1.0
                    return sign, l2
                return sign, l1
        return sign, lv[-1][0]


@dataclass
class Calibration:
    pan: AxisTable
    tilt: AxisTable
    zoom: AxisTable
    calibrated: bool = False

    @staticmethod
    def default(pan_max=0x18, tilt_max=0x14, zoom_max=7):
        # Estimativa grosseira até rodar a calibração de verdade.
        return Calibration(
            AxisTable(1, pan_max, {lv: 12.0 * lv ** 1.4 for lv in range(1, pan_max + 1)}),
            AxisTable(1, tilt_max, {lv: 10.0 * lv ** 1.4 for lv in range(1, tilt_max + 1)}),
            AxisTable(0, zoom_max, {lv: 900.0 * (lv + 1) ** 1.3 for lv in range(0, zoom_max + 1)}),
            False,
        )

    def to_json(self):
        return {
            "calibrated": self.calibrated,
            "pan": {"min": self.pan.min_level, "max": self.pan.max_level, "speeds": self.pan.speeds},
            "tilt": {"min": self.tilt.min_level, "max": self.tilt.max_level, "speeds": self.tilt.speeds},
            "zoom": {"min": self.zoom.min_level, "max": self.zoom.max_level, "speeds": self.zoom.speeds},
        }

    @staticmethod
    def from_json(d):
        def ax(x):
            return AxisTable(x["min"], x["max"], {int(k): float(v) for k, v in x["speeds"].items()})
        return Calibration(ax(d["pan"]), ax(d["tilt"]), ax(d["zoom"]), d.get("calibrated", False))

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_json(), f, indent=2)

    @staticmethod
    def load(path):
        if not os.path.exists(path):
            return Calibration.default()
        with open(path, encoding="utf-8") as f:
            return Calibration.from_json(json.load(f))


# ---------------------------------------------------------------------- medição

def _slope(samples):
    """Regressão linear (t, x) -> unidades/s."""
    n = len(samples)
    if n < 3:
        return 0.0
    mt = sum(s[0] for s in samples) / n
    mx = sum(s[1] for s in samples) / n
    num = sum((s[0] - mt) * (s[1] - mx) for s in samples)
    den = sum((s[0] - mt) ** 2 for s in samples)
    return num / den if den else 0.0


def _measure(cam, start_fn, axis, settle=0.25, duration=1.0, stop_event=None):
    samples = []
    t0 = time.monotonic()
    start_fn()
    last_ts = 0
    while time.monotonic() - t0 < duration:
        if stop_event is not None and stop_event.is_set():
            break
        st = cam.wait_new_state(last_ts, 0.3)
        last_ts = st.ts
        if st.ts - t0 >= settle:
            samples.append((st.ts, getattr(st, axis)))
    cam.stop_all()
    # descarta o trecho em que bateu no fim de curso (posição parou de mudar)
    trimmed = samples[:]
    while len(trimmed) > 4 and trimmed[-1][1] == trimmed[-2][1] == trimmed[-3][1]:
        trimmed.pop()
    return abs(_slope(trimmed))


QUICK_PAN = [1, 2, 3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24]
QUICK_TILT = [1, 2, 3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20]


def run_calibration(cam, progress=None, stop_event=None, full=False):
    """Mede as velocidades reais. A câmera vai se mexer bastante: deixe o
    espaço livre. Duração: ~1 min (rápida) ou ~3 min (completa)."""
    v = cam.visca
    pan_levels = list(range(1, v.pan_speed_max + 1)) if full else [x for x in QUICK_PAN if x <= v.pan_speed_max]
    tilt_levels = list(range(1, v.tilt_speed_max + 1)) if full else [x for x in QUICK_TILT if x <= v.tilt_speed_max]
    zoom_levels = list(range(0, v.zoom_speed_max + 1))
    total = len(pan_levels) + len(tilt_levels) + len(zoom_levels)
    done = 0

    def report(msg):
        if progress:
            progress(done / total, msg)

    def stopped():
        return stop_event is not None and stop_event.is_set()

    cal = Calibration.default(v.pan_speed_max, v.tilt_speed_max, v.zoom_speed_max)
    cal.pan.speeds, cal.tilt.speeds, cal.zoom.speeds = {}, {}, {}

    # PAN: parte do centro, alterna direção; duração menor nos níveis altos
    cam.goto_and_wait(0, 0, None, timeout=10, stop_event=stop_event)
    direction = 1
    for lv in pan_levels:
        if stopped():
            return None
        report(f"Pan nível {lv}")
        dur = 1.6 if lv <= 4 else (1.0 if lv <= 12 else 0.6)
        s = _measure(cam, lambda: cam.drive(direction, 0, lv, 1, force=True), "pan",
                     settle=0.2 if lv > 4 else 0.3, duration=dur, stop_event=stop_event)
        cal.pan.speeds[lv] = s
        direction = -direction
        cam.goto_and_wait(0, 0, None, timeout=8, stop_event=stop_event)
        done += 1

    # TILT: o curso para baixo é curto, então sobe e volta ao centro
    for lv in tilt_levels:
        if stopped():
            return None
        report(f"Tilt nível {lv}")
        dur = 1.4 if lv <= 4 else (0.8 if lv <= 10 else 0.45)
        s = _measure(cam, lambda: cam.drive(0, 1, 1, lv, force=True), "tilt",
                     settle=0.2 if lv > 4 else 0.3, duration=dur, stop_event=stop_event)
        cal.tilt.speeds[lv] = s
        cam.goto_and_wait(0, 0, None, timeout=8, stop_event=stop_event)
        done += 1

    # ZOOM: do wide para tele
    st = cam.get_state()
    for lv in zoom_levels:
        if stopped():
            return None
        report(f"Zoom nível {lv}")
        cam.goto_and_wait(st.pan, st.tilt, 0, timeout=10, stop_event=stop_event)
        s = _measure(cam, lambda: cam.zoom(1, lv, force=True), "zoom",
                     settle=0.25, duration=1.2 if lv < 4 else 0.7, stop_event=stop_event)
        cal.zoom.speeds[lv] = s
        done += 1

    cam.goto_and_wait(0, 0, 0, timeout=10, stop_event=stop_event)
    # garante monotonicidade (ruído de medição)
    for axis in (cal.pan, cal.tilt, cal.zoom):
        prev = 0.0
        for lv in sorted(axis.speeds):
            axis.speeds[lv] = max(axis.speeds[lv], prev + 1e-3)
            prev = axis.speeds[lv]
    cal.calibrated = True
    report("Calibração concluída")
    return cal
