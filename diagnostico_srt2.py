"""Mede fluidez e atraso do SRT (comparado ao NDI e ao RTSP), sem mover a câmera.
Resultado em diagnostico_srt2.txt"""
import json
import os
import sys
import threading
import time

import numpy as np
import cv2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ptz.srt import SRTSource, HAVE_AV
from ptz.ndi import hard_exit, NDISource
from ptz.video import VideoSource

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
base = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(base, "dados", "config.json"), encoding="utf-8"))
lat = {"ndi": 0.32, "rtsp": 0.6}
try:
    lat.update(json.load(open(os.path.join(base, "dados", "atraso.json"), encoding="utf-8")))
except Exception:
    pass
if not HAVE_AV:
    print("PyAV não está instalado.")
    sys.exit(1)
import av
print("PyAV", av.__version__, "· FFmpeg", av.library_versions.get("libavformat"))

srt = SRTSource(host=HOST, port=1600, stream=1, latency_ms=120, log=print)
ndi = NDISource(host=HOST, name=cfg.get("ndi_name"))
rtsp = VideoSource(url=cfg.get("rtsp_url"), host=HOST, transport="tcp")
for s in (srt, ndi, rtsp):
    s.start()
end = time.monotonic() + 20
while time.monotonic() < end and not all(s.status == "ao vivo" for s in (srt, ndi, rtsp)):
    time.sleep(0.2)
print("SRT:", srt.status, srt.frame_size, "| NDI:", ndi.status, "| RTSP:", rtsp.status)
if srt.status != "ao vivo":
    print("O SRT não abriu.")
    sys.exit(1)

DUR = 30
stop_at = time.monotonic() + DUR
series = {"srt": [], "ndi": [], "rtsp": []}
arrivals = {"srt": [], "ndi": [], "rtsp": []}


def run(name, src):
    prev, last = None, 0
    while time.monotonic() < stop_at:
        f, ts = src.latest()
        if f is None or ts == last:
            time.sleep(0.002)
            continue
        last = ts
        arrivals[name].append(time.monotonic())
        g = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32)
        if prev is not None:
            series[name].append((ts, float(np.mean(np.abs(g - prev)))))
        prev = g


print(f"Medindo por {DUR} s…")
ths = [threading.Thread(target=run, args=(n, s)) for n, s in (("srt", srt), ("ndi", ndi), ("rtsp", rtsp))]
[t.start() for t in ths]; [t.join() for t in ths]
for s in (srt, ndi, rtsp):
    s.stop()

for name in ("srt", "ndi", "rtsp"):
    a = arrivals[name]
    gaps = sorted(b - c for c, b in zip(a, a[1:]))
    if not gaps:
        print(f"{name.upper():5s} sem quadros")
        continue
    print(f"{name.upper():5s} {len(a) / DUR:5.1f} quadros/s · maior pausa {gaps[-1] * 1000:4.0f} ms · "
          f"pausas >100 ms: {sum(1 for g in gaps if g > 0.1)}")


def lag(a, b):
    """quanto b chega DEPOIS de a (s)"""
    t0 = max(a[0][0], b[0][0]) + 1; t1 = min(a[-1][0], b[-1][0]) - 1
    grid = np.arange(t0, t1, 0.01)
    ea = np.interp(grid, [x[0] for x in a], [x[1] for x in a])
    eb = np.interp(grid, [x[0] for x in b], [x[1] for x in b])
    ea = (ea - ea.mean()) / (ea.std() + 1e-9); eb = (eb - eb.mean()) / (eb.std() + 1e-9)
    best, bl = -9, 0
    for L in range(-150, 151):
        c = float(np.mean(ea[: len(ea) - L] * eb[L:])) if L >= 0 else float(np.mean(ea[-L:] * eb[: len(eb) + L]))
        if c > best:
            best, bl = c, L
    return bl / 100, best


l1, c1 = lag(series["ndi"], series["srt"])
l2, c2 = lag(series["srt"], series["rtsp"])
print(f"\nSRT chega {l1 * 1000:+.0f} ms em relação ao NDI (correlação {c1:.2f})")
print(f"RTSP chega {l2 * 1000:+.0f} ms em relação ao SRT (correlação {c2:.2f})")
est = lat["ndi"] + l1
print(f"Atraso estimado do SRT: {est * 1000:.0f} ms  (NDI ~{lat['ndi'] * 1000:.0f} ms, RTSP ~{lat['rtsp'] * 1000:.0f} ms)")
if min(c1, c2) >= 0.3:
    lat["srt"] = round(est, 2)
    json.dump(lat, open(os.path.join(base, "dados", "atraso.json"), "w", encoding="utf-8"), indent=2)
    print("Atraso do SRT salvo.")

sys.stdout.flush()
hard_exit(0)   # a biblioteca do NDI segura o processo aberto; sai na marra
