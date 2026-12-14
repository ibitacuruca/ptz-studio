"""Duas pessoas se cruzando na frente da câmera (simulada). O alvo deve continuar o mesmo."""
import sys, os, time, threading, math, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import cv2
from ptz.sim_camera import SimCamera
from ptz.camera import Camera
from ptz.calibration import Calibration
from ptz.tracking import Tracker, FovModel, TrackSettings

SCEN = os.environ.get("SCEN", "diferentes")
LAT = 0.6
random.seed(1)
# porta 0 = qualquer livre (no Windows do GitHub algumas portas fixas são reservadas)
sim = SimCamera(port=0); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", sim.port, mode="udp"); assert cam.connect()
def true_fov(z):
    r = math.exp(math.log(20) * z / 16384); return 920 / r, 518 / r
fov = FovModel({0: (920, 518), 16384: (46, 26)}, True)
T0 = time.monotonic()
# pessoas: posição x no palco (unid. de pan), cabeça em tilt 60, altura 160 unid.
def path_a(t):   # alvo: anda para a direita
    return -250 + min(max(t - 2, 0), 9) * 50
def path_b(t):   # outra pessoa: anda para a esquerda, passa NA FRENTE do alvo
    return 250 - min(max(t - 2, 0), 9) * 50
shirt_b = (40, 40, 200) if SCEN == "iguais" else (200, 90, 30)   # BGR
PEOPLE = [dict(name="A", path=path_a, shirt=(40, 40, 200), pants=(40, 40, 40), depth=2),
          dict(name="B", path=path_b, shirt=shirt_b, pants=(120, 160, 190) if SCEN != "iguais" else (40, 40, 40), depth=1)]

class FakeVideo:
    def __init__(self): self.buf = []; self.frame = None; self.ts = 0; self.boxes = {}
    def run(self):
        while True:
            now = time.monotonic(); t = now - T0
            pw, th = true_fov(sim.zoom)
            f = np.full((360, 640, 3), (90, 100, 95), np.uint8)
            vis = []
            for p in sorted(PEOPLE, key=lambda p: -p["depth"]):      # mais longe primeiro
                x = p["path"](t)
                cx = 0.5 + (x - sim.pan) / pw
                top = 0.5 - (60 - sim.tilt) / th
                hh = 160 / th; ww = hh * 0.38
                b = [cx - ww / 2, top, cx + ww / 2, top + hh]
                X1, Y1, X2, Y2 = [int(v * s) for v, s in zip(b, (640, 360, 640, 360))]
                cv2.rectangle(f, (X1, Y1), (X2, Y1 + (Y2 - Y1) * 15 // 100), (150, 180, 220), -1)   # cabeça
                cv2.rectangle(f, (X1, Y1 + (Y2 - Y1) * 15 // 100), (X2, Y1 + (Y2 - Y1) * 53 // 100), p["shirt"], -1)
                cv2.rectangle(f, (X1, Y1 + (Y2 - Y1) * 53 // 100), (X2, Y2), p["pants"], -1)
                vis.append((p, b))
            # detecções: some quem está mais de 60% coberto por alguém na frente
            dets = []
            for p, b in vis:
                cover = 0
                for q, c in vis:
                    if q["depth"] < p["depth"]:
                        ix = max(0, min(b[2], c[2]) - max(b[0], c[0]))
                        cover = max(cover, ix / (b[2] - b[0]))
                if cover > 0.6 or random.random() < 0.08:
                    continue
                j = [random.gauss(0, 0.004) for _ in range(4)]
                dets.append(tuple(np.clip(np.array(b) + j, 0, 1)))
            self.buf.append((now + LAT, f, dets))
            while self.buf and self.buf[0][0] <= now:
                _, fr, ds = self.buf.pop(0)
                self.boxes[id(fr)] = ds
                self.frame, self.ts = fr, now
            time.sleep(1 / 30)
    def latest(self): return self.frame, self.ts

class FakeDet:
    def __init__(self, v): self.v = v; self.last_ms = 70
    def detect(self, frame):
        time.sleep(0.07)
        return [(b[0] * 640, b[1] * 360, b[2] * 640, b[3] * 360, 0.9) for b in self.v.boxes.get(id(frame), [])
                if b[2] > 0.01 and b[0] < 0.99]

v = FakeVideo(); threading.Thread(target=v.run, daemon=True).start()
logs = []
tr = Tracker(cam, v, FakeDet(v), Calibration.default(), fov, TrackSettings(video_latency=LAT), log=logs.append)
cam.goto_and_wait(-250, 60, 3000)
tr.start(); time.sleep(1.2)
tr.lock_at(0.5, 0.45)            # operador clica no alvo (A está no centro)
tr.set_following(True)
on_a = on_b = 0
while time.monotonic() - T0 < 16:
    t = time.monotonic() - T0
    st = cam.get_state()
    da, db = abs(st.pan - path_a(t)), abs(st.pan - path_b(t))
    if t > 3:
        if da + 30 < db: on_a += 1
        elif db + 30 < da: on_b += 1
    time.sleep(0.1)
t = time.monotonic() - T0; st = cam.get_state()
print(f"cenário: roupas {SCEN}")
print(f"  câmera apontando para A (alvo): {on_a} amostras · para B (outra pessoa): {on_b}")
print(f"  posição final: câmera {st.pan}, A em {path_a(t):.0f}, B em {path_b(t):.0f}")
print("  eventos:", [l for l in logs][:6])
tr.stop(); time.sleep(0.2); cam.close(); sim.stop()
