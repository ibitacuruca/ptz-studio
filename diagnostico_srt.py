"""Verifica se o OpenCV deste PC lê SRT e procura o SRT da câmera em portas comuns.
Não mexe na câmera. Resultado em diagnostico_srt.txt"""
import os
import socket
import sys
import time

os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "fflags;nobuffer|flags;low_delay|timeout;3000000"
import cv2

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
print("OpenCV", cv2.__version__)
info = cv2.getBuildInformation()
ff = [l.strip() for l in info.splitlines() if "FFMPEG" in l.upper() or "avformat" in l]
print("FFmpeg no OpenCV:", " | ".join(ff[:4]))

# porta UDP aberta? (SRT é UDP; uma porta fechada costuma responder ICMP "porta inalcançável")
PORTS = [9000, 9001, 10080, 8888, 8890, 1935, 5000, 6000, 7001, 20000, 2000, 4200, 10000, 12345]


def try_srt(url, wait=6.0):
    t0 = time.monotonic()
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    ok = cap.isOpened()
    frame_ok = False
    size = None
    if ok:
        r, f = cap.read()
        frame_ok = bool(r and f is not None)
        if frame_ok:
            size = (f.shape[1], f.shape[0])
    cap.release()
    return ok, frame_ok, size, time.monotonic() - t0


print("\nTeste de suporte a SRT (endereço inexistente, deve falhar rápido):")
ok, fr, sz, dt = try_srt("srt://127.0.0.1:65000?mode=caller&timeout=1000000")
print(f"  aberto={ok} quadro={fr} ({dt:.1f}s)  — veja acima se apareceu 'Protocol not found'")

print(f"\nProcurando SRT da câmera em {HOST} (modo caller, a câmera como listener):")
found = None
for p in PORTS:
    url = f"srt://{HOST}:{p}?mode=caller&latency=80000&timeout=3000000"
    ok, fr, sz, dt = try_srt(url)
    print(f"  porta {p:5d}: aberto={ok} quadro={fr} {sz or ''} ({dt:.1f}s)")
    if fr:
        found = url
        break
print("\nRESULTADO:", f"SRT encontrado: {found}" if found else
      "nenhuma porta respondeu. Precisamos das configurações SRT da câmera (modo e porta).")
