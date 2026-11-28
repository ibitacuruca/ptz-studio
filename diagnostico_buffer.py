"""Fluidez do NDI e simulação de buffer (quantas travadas sobram x quanto atraso soma).
Não mexe na câmera. Resultado em diagnostico_buffer.txt"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ptz.ndi import hard_exit, NDISource

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
base = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(base, "dados", "config.json"), encoding="utf-8"))
lat_ndi = 0.32
try:
    lat_ndi = json.load(open(os.path.join(base, "dados", "atraso.json"), encoding="utf-8")).get("ndi", 0.32)
except Exception:
    pass
DUR = 30
src = NDISource(host=HOST, name=cfg.get("ndi_name"))
src.trace = []
src.start()
end = time.monotonic() + 15
while time.monotonic() < end and src.status != "ao vivo":
    time.sleep(0.1)
print("NDI:", src.status, src.frame_size)
time.sleep(2)
src.trace.clear()
time.sleep(DUR)
src.stop()
tr = list(src.trace)
if len(tr) < 50:
    print("Poucos quadros com horário da câmera; não dá para simular o buffer.")
    sys.exit(1)
arr = [a for a, _ in tr]
gaps = sorted(b - a for a, b in zip(arr, arr[1:]))
print(f"Fluidez: {len(tr) / DUR:.1f} quadros/s · maior pausa {gaps[-1] * 1000:.0f} ms · "
      f"pausas >100 ms: {sum(1 for g in gaps if g > 0.1)} em {DUR} s")
d = [a - c for a, c in tr]
dmin = min(d)
jit = [x - dmin for x in d]
mean_jit = sum(jit) / len(jit)
base_lat = max(0.05, lat_ndi - mean_jit)      # atraso do quadro mais rápido
print(f"Variação de chegada: média {mean_jit * 1000:.0f} ms · pior {max(jit) * 1000:.0f} ms")
print("\nBuffer   travadas que sobram (em 30 s)   atraso do preview")
for B in (0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3):
    late = [j > B for j in jit]
    stalls = sum(1 for i in range(1, len(late)) if late[i] and not late[i - 1])
    print(f"{int(B * 1000):4d} ms   {stalls:5d}                            ~{(base_lat + B) * 1000:.0f} ms")
print(f"\n(RTSP, para comparar: ~600 ms e nenhuma travada)")

sys.stdout.flush()
hard_exit(0)   # a biblioteca do NDI segura o processo aberto; sai na marra
