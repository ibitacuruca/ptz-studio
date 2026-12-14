"""(ZOOM=1: com zoom automático) Pregador quase parado, gesticulando (braços para cima) e com a caixa da detecção instável.
Mede quanto a câmera sobe e desce sem necessidade."""
import sys, os, time, threading, math, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from ptz.sim_camera import SimCamera
from ptz.camera import Camera
from ptz.calibration import Calibration
from ptz.tracking import Tracker, FovModel, TrackSettings
import ptz.tracking as T

LAT = 0.6
random.seed(3)
# porta 0 = qualquer livre (no Windows do GitHub algumas portas fixas são reservadas)
sim = SimCamera(port=0); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", sim.port, mode="udp"); assert cam.connect()
def true_fov(z):
    r = math.exp(math.log(20) * z / 16384); return 920 / r, 518 / r
fov = FovModel({0: (920, 518), 16384: (46, 26)}, True)
T0 = time.monotonic()
HEAD = 60.0     # topo da cabeça no palco (unid. de tilt)
def preacher_x(t):          # anda devagar de um lado para o outro do púlpito
    return 40 * math.sin(t / 6.0)
def arms_up(t):             # levanta os braços ~1,2 s a cada ~4 s
    return (t % 4.3) < 1.2 and t > 3

class FakeVideo:
    def __init__(self): self.buf = []; self.frame = None; self.ts = 0; self.boxes = {}
    def run(self):
        while True:
            now = time.monotonic(); t = now - T0
            pw, th = true_fov(sim.zoom)
            x = preacher_x(t)
            cx = 0.5 + (x - sim.pan) / pw
            top = 0.5 - (HEAD - sim.tilt) / th
            ph = float(os.environ.get('PH', '170')) / th        # altura da pessoa no quadro
            if arms_up(t):
                top -= 0.22 * ph                        # mãos acima da cabeça
            top += random.gauss(0, 0.025)               # caixa tremendo
            bot = top + ph if random.random() < 0.5 else top + ph * 0.55   # púlpito esconde as pernas às vezes
            w = ph * (0.55 if arms_up(t) else 0.38) * 360 / 640   # largura na proporção 16:9
            b = (cx - w / 2, max(0.0, top), cx + w / 2, min(1.0, bot))
            f = np.zeros((360, 640, 3), np.uint8)
            self.buf.append((now + LAT, f, b))
            while self.buf and self.buf[0][0] <= now:
                _, fr, bb = self.buf.pop(0)
                self.boxes[id(fr)] = bb
                self.frame, self.ts = fr, now
            time.sleep(1 / 30)
    def latest(self): return self.frame, self.ts

class FakeDet:
    def __init__(self, v): self.v = v; self.last_ms = 70
    def detect(self, frame):
        time.sleep(0.09)
        b = self.v.boxes.get(id(frame))
        if not b or b[2] < 0.02 or b[0] > 0.98 or b[3] <= b[1]: return []
        return [(b[0] * 640, b[1] * 360, b[2] * 640, b[3] * 360, 0.9)]

v = FakeVideo(); threading.Thread(target=v.run, daemon=True).start()
tr = Tracker(cam, v, FakeDet(v), Calibration.default(), fov,
             TrackSettings(video_latency=LAT, framing=os.environ.get("FRAMING", "Meio corpo"),
                           auto_zoom=os.environ.get("ZOOM") == "1",
                           deadzone_x=float(os.environ.get("DZ", "0.08")),
                           deadzone_y=float(os.environ.get("DZ", "0.08")) * 1.25), log=lambda m: None)
# começa já enquadrado em meio corpo
Z0 = int(os.environ.get("Z0", "9000"))
pw0, th0 = true_fov(Z0)
cam.goto_and_wait(0, round(HEAD - (0.5 - float(os.environ.get("TOP0", "0.12"))) * th0), Z0)
tr.start(); tr.set_following(True)
tilts, pans, zooms, heads = [], [], [], []
while time.monotonic() - T0 < float(os.environ.get("DUR", "30")):
    st = cam.get_state(); tilts.append(st.tilt); pans.append((time.monotonic() - T0, st.pan)); zooms.append(st.zoom)
    _, thx = true_fov(st.zoom); heads.append(0.5 - (HEAD - st.tilt) / thx)
    time.sleep(0.05)
tr.stop(); time.sleep(0.2)
d = np.diff(tilts); travel = float(np.abs(d).sum())
sg = np.sign(d); sg = sg[sg != 0]; rev = int(np.sum(sg[1:] != sg[:-1])) if len(sg) > 1 else 0
_, th = true_fov(cam.get_state().zoom)
errs = [abs(p - preacher_x(t)) / true_fov(Z0)[0] for t, p in pans if t > 5]
dz = np.sign(np.diff(zooms)); dz = dz[dz != 0]; zrev = int(np.sum(dz[1:] != dz[:-1])) if len(dz) > 1 else 0
cut = sum(1 for h in heads[100:] if h < 0.0) / max(1, len(heads[100:]))
print(f"zoom: {zooms[0]} -> {zooms[-1]} · inversões de zoom: {zrev} · tempo com a cabeça cortada (após 5 s): {100*cut:.0f}% · cabeça final em {heads[-1]:.2f}")
print(f"tilt percorrido: {travel:.0f} unid. ({travel / th:.2f} alturas de quadro) · inversões de direção: {rev}")
print(f"faixa de tilt: {min(tilts)} a {max(tilts)} · erro horizontal médio: {100 * sum(errs) / len(errs):.1f}% do quadro")
cam.close(); sim.stop()
