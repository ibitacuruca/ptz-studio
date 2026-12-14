import sys, os, time, threading, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from ptz.sim_camera import SimCamera
from ptz.camera import Camera
from ptz.calibration import Calibration
from ptz.tracking import Tracker, FovModel, TrackSettings

LAT = 0.25
# porta 0 = qualquer livre (no Windows do GitHub algumas portas fixas são reservadas)
sim = SimCamera(port=0); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", sim.port, mode="udp"); assert cam.connect()
cal = Calibration.default()
# campo de visão "real" da câmera simulada
def true_fov(z):
    r = math.exp(math.log(20) * z / 16384)
    return 1100 / r, 620 / r
fov = FovModel({0: (1100, 620), 16384: (55, 31)}, True)

person = {"x": 0.0, "y": 150.0}   # posição da cabeça no "mundo" (unid. pan/tilt)
t_start = time.monotonic()
def person_path(t):
    # parado 4s, anda para a direita 6s, parado 4s, volta rápido 4s, parado 4s
    if t < 4: return 0
    if t < 10: return (t - 4) / 6 * 600
    if t < 14: return 600
    if t < 18: return 600 - (t - 14) / 4 * 900
    return -300

class FakeVideo:
    def __init__(self):
        self.buf = []; self.frame = None; self.ts = 0
        self.boxes = {}
    def run(self):
        while True:
            now = time.monotonic()
            st = cam.get_state()  # posição "agora"; o quadro sai LAT depois
            px = person_path(now - t_start); person["x"] = px
            pw, th = true_fov(sim.zoom)
            hx = 0.5 + (px - sim.pan) / pw
            hy = 0.3 - (person["y"] - sim.tilt) / th
            bh = 0.55 * (1100 / pw) / 2.2; bw = bh * 0.35
            box = (hx - bw/2, hy - 0.09*bh, hx + bw/2, hy - 0.09*bh + bh)
            self.buf.append((now + LAT, box))
            while self.buf and self.buf[0][0] <= now:
                _, b = self.buf.pop(0)
                f = np.zeros((360, 640, 3), np.uint8)
                self.boxes[id(f)] = b
                self.frame, self.ts = f, now
            time.sleep(1/30)
    def latest(self): return self.frame, self.ts

class FakeDet:
    def __init__(self, v): self.v = v
    def detect(self, frame):
        time.sleep(0.07)  # ~14 fps como no Ryzen
        b = self.v.boxes.get(id(frame))
        if not b: return []
        x1, y1, x2, y2 = b
        if x2 < 0 or x1 > 1 or y2 < 0 or y1 > 1: return []
        return [(max(0,x1)*640, max(0,y1)*360, min(1,x2)*640, min(1,y2)*360, 0.9)]

v = FakeVideo(); threading.Thread(target=v.run, daemon=True).start()
import ptz.tracking as T
T._hist = lambda frame, box: None   # quadro sintético não tem cor
tr = Tracker(cam, v, FakeDet(v), cal, fov, TrackSettings(video_latency=float(os.environ.get("SETLAT", LAT))), log=print)
cam.goto_and_wait(-150, 150, 2000)
tr.start(); tr.set_following(True)
log = []
while time.monotonic() - t_start < 24:
    st = cam.get_state()
    pw, _ = true_fov(st.zoom)
    log.append((time.monotonic() - t_start, (person["x"] - st.pan) / pw, st.pan, tr.status))
    time.sleep(0.05)
tr.stop(); time.sleep(0.2); cam.close(); sim.stop()
def seg(a, b):
    e = [abs(x[1]) for x in log if a <= x[0] < b]
    return max(e), sum(e)/len(e)
for name, a, b in [("aquisição (0-4s)", 1.5, 4), ("andando (4-10s)", 5, 10), ("parado (10-14s)", 11, 14), ("volta rápida (14-18s)", 15, 18), ("parado (18-24s)", 19, 24)]:
    mx, av = seg(a, b); print(f"{name:24s} erro médio {av*100:4.1f}% do quadro, máx {mx*100:4.1f}%")
# oscilação: inversões de direção da câmera quando a pessoa está parada
pans = [x[2] for x in log if 11 <= x[0] < 14 or 20 <= x[0] < 24]
d = np.sign(np.diff(pans)); d = d[d != 0]
print("inversões de direção parado:", int(np.sum(d[1:] != d[:-1])) if len(d) > 1 else 0)
print("status final:", log[-1][3])
