"""Mede o atraso do vídeo NDI comparado ao RTSP, SEM mover a câmera.
Precisa de movimento na cena (pessoas se mexendo). Resultado em diagnostico_atraso.txt"""
import json
import os
import sys
import time

import numpy as np
import cv2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ptz.video import VideoSource
from ptz.ndi import hard_exit, NDISource, NDILib, BANDWIDTH_HIGHEST

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
DUR = 30
base = os.path.dirname(os.path.abspath(__file__))
cfg = {}
try:
    cfg = json.load(open(os.path.join(base, "dados", "config.json"), encoding="utf-8"))
except Exception:
    pass
lat_rtsp = 0.6
try:
    lat_rtsp = json.load(open(os.path.join(base, "dados", "campo_de_visao.json"), encoding="utf-8")).get("latency") or 0.6
except Exception:
    pass

print("NDI Runtime:", NDILib.get().path)
names = NDILib.get().find_sources(4.0, extra_ips=HOST)
print("Fontes NDI encontradas:", names or "nenhuma")
MODE = sys.argv[2] if len(sys.argv) > 2 else "ndi"
if MODE == "udp":
    # compara RTSP por UDP (no lugar do NDI) com RTSP por TCP
    ndi = VideoSource(url=cfg.get("rtsp_url"), host=HOST, transport="udp", log=print)
    rtsp = VideoSource(url=cfg.get("rtsp_url"), host=HOST, transport="tcp", log=print)
else:
    ndi = NDISource(host=HOST, log=print, bandwidth=BANDWIDTH_HIGHEST)
    rtsp = VideoSource(url=cfg.get("rtsp_url"), host=HOST, transport=cfg.get("rtsp_transport", "tcp"), log=print)
ndi.start(); rtsp.start()
t_end = time.monotonic() + 15
while time.monotonic() < t_end and not (ndi.status == "ao vivo" and rtsp.status == "ao vivo"):
    time.sleep(0.2)
print("NDI:", ndi.status, ndi.frame_size, "| RTSP:", rtsp.status, rtsp.frame_size)
if ndi.status != "ao vivo" or rtsp.status != "ao vivo":
    print("Não foi possível abrir os dois vídeos.")
    sys.exit(1)

def energy_series(src, out):
    prev, last = None, 0
    while time.monotonic() < stop_at:
        f, ts = src.latest()
        if f is None or ts == last:
            time.sleep(0.003)
            continue
        last = ts
        g = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32)
        if prev is not None:
            out.append((ts, float(np.mean(np.abs(g - prev)))))
        prev = g

import threading
stop_at = time.monotonic() + DUR
a, b = [], []
print(f"Medindo por {DUR} s… (precisa de gente se mexendo na imagem)")
th = [threading.Thread(target=energy_series, args=(ndi, a)), threading.Thread(target=energy_series, args=(rtsp, b))]
[t.start() for t in th]; [t.join() for t in th]
ndi.stop(); rtsp.stop()
fps_a = len(a) / DUR; fps_b = len(b) / DUR
t0 = max(a[0][0], b[0][0]) + 1; t1 = min(a[-1][0], b[-1][0]) - 1
grid = np.arange(t0, t1, 0.01)
ea = np.interp(grid, [x[0] for x in a], [x[1] for x in a])
eb = np.interp(grid, [x[0] for x in b], [x[1] for x in b])
ea = (ea - ea.mean()) / (ea.std() + 1e-9); eb = (eb - eb.mean()) / (eb.std() + 1e-9)
best, best_lag = -9, 0
for lag in range(-150, 151):            # RTSP atrasado em relação ao NDI = lag positivo
    if lag >= 0:
        c = float(np.mean(ea[: len(ea) - lag] * eb[lag:]))
    else:
        c = float(np.mean(ea[-lag:] * eb[: len(eb) + lag]))
    if c > best:
        best, best_lag = c, lag
lag_s = best_lag / 100
lat_ndi = lat_rtsp - lag_s
A_NAME = "RTSP-UDP" if MODE == "udp" else "NDI"
B_NAME = "RTSP-TCP" if MODE == "udp" else "RTSP"
print(f"\nQuadros por segundo: {A_NAME} {fps_a:.0f} · {B_NAME} {fps_b:.0f}")
print(f"O {B_NAME} chega {lag_s * 1000:.0f} ms DEPOIS do {A_NAME} (correlação {best:.2f}; acima de 0,3 é confiável)")
if MODE == "udp":
    sys.exit(0)
print(f"Atraso do RTSP (medido na calibração): {lat_rtsp * 1000:.0f} ms")
print(f"Atraso estimado do NDI: {lat_ndi * 1000:.0f} ms")
if best >= 0.3:
    json.dump({"ndi": round(max(0.05, lat_ndi), 2), "rtsp": round(lat_rtsp, 2), "correlacao": round(best, 2)},
              open(os.path.join(base, "dados", "atraso.json"), "w", encoding="utf-8"), indent=2)
    print("Valores salvos na configuração do programa.")
else:
    print("Correlação baixa: repita com mais movimento na cena.")

sys.stdout.flush()
hard_exit(0)   # a biblioteca do NDI segura o processo aberto; sai na marra
