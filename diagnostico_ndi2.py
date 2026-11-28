"""Diagnóstico do NDI travando: descobre ONDE está o problema, sem mover a câmera.

Para cada configuração, recebe o vídeo por 15 s e mede:
  - chegada dos quadros no PC (fluidez que o programa enxerga);
  - horário em que a CÂMERA gerou cada quadro (se já vier aos trancos, o problema é câmera/rede);
  - quadros descartados pelo próprio NDI (decodificador não dá conta);
  - uso de processador deste programa.
Resultado em diagnostico_ndi2.txt.
"""
import ctypes
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
try:
    import cv2
except Exception:
    cv2 = None
from ptz.ndi import (hard_exit, NDILib, pick_camera_source, _RecvCreate, _Source, _VideoFrame, _MetadataFrame,
                     _Performance, HWACCEL_ON, BANDWIDTH_HIGHEST, BANDWIDTH_LOWEST, FRAME_VIDEO)

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
SECS = 15
COLOR_BGRX, COLOR_FASTEST = 0, 100

lib = NDILib.get()
L = lib.L
names = lib.find_sources(4.0, extra_ips=HOST)
name = pick_camera_source(names, HOST)
print("NDI Runtime:", lib.path)
print("Fontes NDI:", names)
if not name:
    print("Câmera não encontrada no NDI.")
    sys.stdout.flush()
    hard_exit(1)
print("Usando:", name)
print("Processador: %d núcleos lógicos" % os.cpu_count())
print()


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * p))] if v else 0


def run(label, hw, color, bandwidth=BANDWIDTH_HIGHEST, convert=True):
    rc = _RecvCreate(_Source(name.encode("utf-8"), None), color, bandwidth, False, b"PTZ Studio diag")
    recv = L.NDIlib_recv_create_v3(ctypes.byref(rc))
    if hw:
        md = _MetadataFrame(len(HWACCEL_ON), 0, HWACCEL_ON)
        L.NDIlib_recv_send_metadata(recv, ctypes.byref(md))
    vf = _VideoFrame()
    arr, cam, res, fourcc, fr = [], [], None, 0, ""
    t_start = time.monotonic()
    warm = t_start + 3.0
    end = warm + SECS
    cpu0 = None
    work = []
    while time.monotonic() < end:
        ft = L.NDIlib_recv_capture_v2(recv, ctypes.byref(vf), None, None, 500)
        if ft != FRAME_VIDEO:
            continue
        now = time.monotonic()
        t0 = time.perf_counter()
        w, h, stride = vf.xres, vf.yres, vf.line_stride_in_bytes
        if convert and color == COLOR_BGRX and cv2 is not None:
            buf = np.ctypeslib.as_array(vf.p_data, shape=(h * stride,))
            img = buf.reshape(h, stride)[:, : w * 4].reshape(h, w, 4)
            small = cv2.resize(img, (640, int(h * 640 / w)), interpolation=cv2.INTER_AREA)
            cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
        res, fourcc = (w, h), vf.FourCC
        fr = f"{vf.frame_rate_N}/{vf.frame_rate_D}"
        ts = vf.timestamp
        L.NDIlib_recv_free_video_v2(recv, ctypes.byref(vf))
        if now < warm:
            continue
        if cpu0 is None:
            cpu0, wall0 = time.process_time(), now
            p0, d0 = _Performance(), _Performance()
            L.NDIlib_recv_get_performance(recv, ctypes.byref(p0), ctypes.byref(d0))
        work.append(time.perf_counter() - t0)
        arr.append(now)
        if 0 < ts < 0x7FFFFFFFFFFFFFFF:
            cam.append(ts * 1e-7)
    p1, d1 = _Performance(), _Performance()
    L.NDIlib_recv_get_performance(recv, ctypes.byref(p1), ctypes.byref(d1))
    cpu = (time.process_time() - cpu0) / max(1e-3, time.monotonic() - wall0) * 100 if cpu0 is not None else 0
    L.NDIlib_recv_destroy(recv)
    if len(arr) < 10:
        print(f"{label}: quase nenhum quadro chegou ({len(arr)})")
        return
    g = [(b - a) * 1000 for a, b in zip(arr, arr[1:])]
    gc = [(b - a) * 1000 for a, b in zip(cam, cam[1:])]
    fcc = bytes([(fourcc >> (8 * i)) & 0xFF for i in range(4)]).decode("ascii", "replace")
    dropped = d1.video_frames - d0.video_frames
    total = p1.video_frames - p0.video_frames
    print(f"== {label}")
    print(f"   resolução {res} · formato {fcc} · taxa da fonte {fr}")
    print(f"   CHEGADA no PC : {len(arr) / SECS:5.1f} q/s · típico {pct(g, .5):4.0f} ms · 95% até {pct(g, .95):4.0f} ms"
          f" · maior pausa {max(g):5.0f} ms · pausas >100 ms: {sum(1 for x in g if x > 100)}")
    if gc:
        print(f"   NA CÂMERA     : típico {pct(gc, .5):4.0f} ms · 95% até {pct(gc, .95):4.0f} ms"
              f" · maior pausa {max(gc):5.0f} ms · pausas >100 ms: {sum(1 for x in gc if x > 100)}")
    print(f"   descartados pelo NDI: {dropped} de {total} · processador deste programa: {cpu:4.0f}% "
          f"(100% = 1 núcleo) · trabalho por quadro {pct(work, .5) * 1000:.1f} ms")
    print()
    sys.stdout.flush()
    time.sleep(1.0)


run("1) Como o programa fazia: decodifica no PROCESSADOR", hw=False, color=COLOR_BGRX)
run("2) Decodifica na PLACA DE VÍDEO (novo)", hw=True, color=COLOR_BGRX)
run("3) Placa de vídeo, só recebendo (sem converter)", hw=True, color=COLOR_FASTEST, convert=False)
run("4) Processador, só recebendo (sem converter)", hw=False, color=COLOR_FASTEST, convert=False)
run("5) Fluxo leve da câmera (baixa resolução)", hw=True, color=COLOR_BGRX, bandwidth=BANDWIDTH_LOWEST)

print("Como ler: se 'NA CÂMERA' já tem pausas, o problema vem da câmera/rede.")
print("Se 'NA CÂMERA' é regular mas 'CHEGADA no PC' tem pausas ou há descartes, o PC não está")
print("dando conta de decodificar; compare 1 (processador) com 2 (placa de vídeo).")
sys.stdout.flush()
hard_exit(0)   # a biblioteca do NDI segura o processo aberto; sai na marra
