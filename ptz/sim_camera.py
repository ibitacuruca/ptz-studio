"""
Simulador de câmera PTZ VISCA over IP, para testar o software sem a câmera.

    python -m ptz.sim_camera            (escuta em 127.0.0.1:52381)

Modela velocidades não lineares, aceleração limitada, atraso de resposta e
limites mecânicos — o suficiente para validar gravação, reprodução e calibração.
"""
import argparse
import socket
import struct
import threading
import time

PAN_MIN, PAN_MAX = -2448, 2448
TILT_MIN, TILT_MAX = -432, 1296
ZOOM_MIN, ZOOM_MAX = 0, 16384


def pan_speed_ups(level):   # unidades/s reais da "câmera" (desconhecidas pelo software)
    return 12.0 * level ** 1.45


def tilt_speed_ups(level):
    return 10.0 * level ** 1.4


def zoom_speed_ups(level):
    return 900.0 * (level + 1) ** 1.3


def nib(b):
    return ((b[0] & 0xF) << 12) | ((b[1] & 0xF) << 8) | ((b[2] & 0xF) << 4) | (b[3] & 0xF)


def s16(v):
    return v - 0x10000 if v & 0x8000 else v


def tonib(v):
    v &= 0xFFFF
    return bytes([(v >> 12) & 0xF, (v >> 8) & 0xF, (v >> 4) & 0xF, v & 0xF])


class SimCamera:
    def __init__(self, host="127.0.0.1", port=52381, latency=0.004, accel=4000.0, reply_port=None):
        self.reply_port = reply_port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, port))
        self.port = self.sock.getsockname()[1]     # port=0: o sistema escolhe uma porta livre
        self.latency = latency
        self.accel = accel
        self.pan = 0.0
        self.tilt = 0.0
        self.zoom = 0.0
        self.v_pan = 0.0
        self.v_tilt = 0.0
        self.v_zoom = 0.0
        self.cmd_pan = 0.0      # velocidade comandada
        self.cmd_tilt = 0.0
        self.cmd_zoom = 0.0
        self.abs_target = None  # (pan, tilt, vp, vt)
        self.zoom_target = None
        self.lock = threading.Lock()
        self.running = True
        self.mute_inquiries = False
        # ajustes de imagem: código -> valor (0x49 saturação fica "não suportado" de propósito)
        self.img = {0x39: 0x00, 0x35: 0x00, 0x4A: 0x06, 0x4B: 0x08, 0x4C: 0x02, 0x4D: 0x0A, 0x3E: 0x03,
                    0x4E: 0x07, 0x33: 0x03, 0x43: 0x80, 0x44: 0x80, 0x42: 0x05, 0x53: 0x02}

    def physics(self):
        last = time.monotonic()
        while self.running:
            time.sleep(0.002)
            now = time.monotonic()
            dt = now - last
            last = now
            with self.lock:
                tp, tt = self.cmd_pan, self.cmd_tilt
                if self.abs_target:
                    ap, at, vp, vt = self.abs_target
                    dp, dtl = ap - self.pan, at - self.tilt
                    tp = max(-vp, min(vp, dp * 6))
                    tt = max(-vt, min(vt, dtl * 6))
                    if abs(dp) < 0.5 and abs(dtl) < 0.5:
                        self.pan, self.tilt = ap, at
                        tp = tt = 0
                        self.abs_target = None
                tz = self.cmd_zoom
                if self.zoom_target is not None:
                    dz = self.zoom_target - self.zoom
                    tz = max(-6000, min(6000, dz * 6))
                    if abs(dz) < 2:
                        self.zoom = self.zoom_target
                        self.zoom_target = None
                        tz = 0
                a = self.accel * dt
                self.v_pan += max(-a, min(a, tp - self.v_pan))
                self.v_tilt += max(-a, min(a, tt - self.v_tilt))
                self.v_zoom += max(-a * 5, min(a * 5, tz - self.v_zoom))
                self.pan = max(PAN_MIN, min(PAN_MAX, self.pan + self.v_pan * dt))
                self.tilt = max(TILT_MIN, min(TILT_MAX, self.tilt + self.v_tilt * dt))
                self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, self.zoom + self.v_zoom * dt))

    def reply(self, addr, seq, msg):
        hdr = struct.pack(">HHI", 0x0111, len(msg), seq)
        if self.reply_port:
            addr = (addr[0], self.reply_port)
        self.sock.sendto(hdr + msg, addr)

    def handle(self, data, addr):
        if len(data) < 8:
            return
        ptype, plen, seq = struct.unpack(">HHI", data[:8])
        m = data[8:8 + plen]
        if ptype == 0x0200:
            self.sock.sendto(struct.pack(">HHI", 0x0201, 1, 0) + b"\x01", addr)
            return
        time.sleep(self.latency)
        if ptype == 0x0110:
            if self.mute_inquiries:      # simula a câmera parando de informar a posição (testes)
                return
            with self.lock:
                if m[:4] == bytes([0x81, 0x09, 0x06, 0x12]):
                    self.reply(addr, seq, b"\x90\x50" + tonib(round(self.pan)) + tonib(round(self.tilt)) + b"\xFF")
                elif m[:4] == bytes([0x81, 0x09, 0x04, 0x47]):
                    self.reply(addr, seq, b"\x90\x50" + tonib(round(self.zoom)) + b"\xFF")
                elif m[:3] == bytes([0x81, 0x09, 0x04]) and m[3] in self.img:
                    v = self.img[m[3]]
                    if m[3] in (0x4A, 0x4B, 0x4C, 0x4D, 0x4E, 0x43, 0x44, 0x42):
                        self.reply(addr, seq, b"\x90\x50" + tonib(v) + b"\xFF")
                    else:
                        self.reply(addr, seq, bytes([0x90, 0x50, v, 0xFF]))
                else:
                    self.reply(addr, seq, b"\x90\x60\x02\xFF")
            return
        # comando
        ok = True
        with self.lock:
            if m[:4] == bytes([0x81, 0x01, 0x06, 0x01]):
                ps, ts, px, tx = m[4], m[5], m[6], m[7]
                self.abs_target = None
                self.cmd_pan = {1: -1, 2: 1, 3: 0}[px] * pan_speed_ups(ps)
                self.cmd_tilt = {1: 1, 2: -1, 3: 0}[tx] * tilt_speed_ups(ts)
            elif m[:4] == bytes([0x81, 0x01, 0x06, 0x02]):
                ps, ts = m[4], m[5]
                self.abs_target = (s16(nib(m[6:10])), s16(nib(m[10:14])),
                                   pan_speed_ups(ps), tilt_speed_ups(ts))
                self.cmd_pan = self.cmd_tilt = 0
            elif m[:4] == bytes([0x81, 0x01, 0x06, 0x04]):
                self.abs_target = (0, 0, pan_speed_ups(24), tilt_speed_ups(20))
            elif m[:4] == bytes([0x81, 0x01, 0x04, 0x07]):
                b = m[4]
                self.zoom_target = None
                if b == 0:
                    self.cmd_zoom = 0
                elif b & 0xF0 == 0x20:
                    self.cmd_zoom = zoom_speed_ups(b & 0x0F)
                elif b & 0xF0 == 0x30:
                    self.cmd_zoom = -zoom_speed_ups(b & 0x0F)
            elif m[:3] == bytes([0x81, 0x01, 0x04]) and m[3] in self.img:
                if len(m) >= 9:
                    self.img[m[3]] = nib(m[4:8])
                else:
                    self.img[m[3]] = m[4]
            elif m[:4] == bytes([0x81, 0x01, 0x04, 0x47]):
                self.zoom_target = nib(m[4:8])
                self.cmd_zoom = 0
        if ok:
            self.reply(addr, seq, b"\x90\x41\xFF")
            self.reply(addr, seq, b"\x90\x51\xFF")

    def serve(self):
        threading.Thread(target=self.physics, daemon=True).start()
        while self.running:
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:
                break
            self.handle(data, addr)

    def stop(self):
        self.running = False
        self.sock.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=52381)
    a = ap.parse_args()
    print(f"Simulador PTZ escutando em {a.host}:{a.port}  (Ctrl+C para sair)")
    SimCamera(a.host, a.port).serve()


if __name__ == "__main__":
    main()
