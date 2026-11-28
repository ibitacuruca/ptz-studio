"""Compara a fluidez do vídeo (intervalo entre quadros) de cada fonte, sem mover a câmera.
Resultado em diagnostico_ndi.txt"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ptz.video import VideoSource
from ptz.ndi import hard_exit, NDISource, NDILib, BANDWIDTH_LOWEST, BANDWIDTH_HIGHEST

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
base = os.path.dirname(os.path.abspath(__file__))
cfg = {}
try:
    cfg = json.load(open(os.path.join(base, "dados", "config.json"), encoding="utf-8"))
except Exception:
    pass
print("Fontes NDI:", NDILib.get().find_sources(4.0, extra_ips=HOST))


def measure(src, label, secs=12):
    src.start()
    end = time.monotonic() + 15
    while time.monotonic() < end and src.status != "ao vivo":
        time.sleep(0.1)
    if src.status != "ao vivo":
        print(f"{label}: não abriu ({src.status})")
        src.stop()
        return
    time.sleep(1.5)                       # descarta o começo
    ts, last = [], 0
    end = time.monotonic() + secs
    while time.monotonic() < end:
        f, t = src.latest()
        if t != last:
            ts.append(t)
            last = t
        time.sleep(0.002)
    src.stop()
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    gaps.sort()
    n = len(gaps)
    fps = n / secs
    p50 = gaps[n // 2] * 1000
    p95 = gaps[int(n * 0.95)] * 1000
    mx = gaps[-1] * 1000
    long_ = sum(1 for g in gaps if g > 0.1)
    print(f"{label:28s} {fps:5.1f} quadros/s · intervalo típico {p50:4.0f} ms · 95% até {p95:4.0f} ms · "
          f"maior pausa {mx:5.0f} ms · pausas >100 ms: {long_} · resolução {src.frame_size}")
    time.sleep(1.0)


measure(NDISource(host=HOST, name=cfg.get("ndi_name"), bandwidth=BANDWIDTH_LOWEST), "NDI leve (atual)")
measure(NDISource(host=HOST, name=cfg.get("ndi_name"), bandwidth=BANDWIDTH_HIGHEST), "NDI qualidade total")
measure(VideoSource(url=cfg.get("rtsp_url"), host=HOST, transport="tcp"), "RTSP sub (TCP)")
measure(VideoSource(url=cfg.get("rtsp_url"), host=HOST, transport="udp"), "RTSP sub (UDP)")

sys.stdout.flush()
hard_exit(0)   # a biblioteca do NDI segura o processo aberto; sai na marra
