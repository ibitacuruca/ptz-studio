"""
Cliente Sony VISCA over IP (UDP, porta padrão 52381).

Formato do pacote:
    [payload type: 2 bytes][payload length: 2 bytes][sequence: 4 bytes][mensagem VISCA]

Tipos usados:
    0x0100  comando VISCA
    0x0110  inquiry VISCA
    0x0111  resposta VISCA (ACK / completion / reply)
    0x0200  comando de controle (reset de sequência)
"""
import socket
import struct
import threading
import time

PT_COMMAND = 0x0100
PT_INQUIRY = 0x0110
PT_REPLY = 0x0111
PT_CONTROL = 0x0200
PT_CONTROL_REPLY = 0x0201


class ViscaError(Exception):
    pass


class ViscaTimeout(ViscaError):
    pass


def to_nibbles(value: int) -> bytes:
    """Inteiro de 16 bits (com sinal ou não) -> 4 bytes 0x0N."""
    v = value & 0xFFFF
    return bytes([(v >> 12) & 0xF, (v >> 8) & 0xF, (v >> 4) & 0xF, v & 0xF])


def from_nibbles(b: bytes) -> int:
    return ((b[0] & 0xF) << 12) | ((b[1] & 0xF) << 8) | ((b[2] & 0xF) << 4) | (b[3] & 0xF)


def signed16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


class ViscaIP:
    """Comunicação de baixo nível. Thread-safe (um lock serializa os envios)."""

    MODES = {
        "udp": "UDP com cabeçalho Sony",
        "udp-52381": "UDP com cabeçalho Sony, respostas na porta local 52381",
        "tcp": "TCP com cabeçalho Sony",
        "tcp-raw": "TCP, VISCA sem cabeçalho",
        "udp-raw": "UDP, VISCA sem cabeçalho",
    }

    def __init__(self, host: str, port: int = 52381, timeout: float = 0.25,
                 mode: str = "udp", pan_speed_max: int = 0x18, tilt_speed_max: int = 0x14,
                 zoom_speed_max: int = 7, local_port: int = None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.mode = mode
        self.sony = mode in ("udp", "udp-52381", "tcp")
        self.tcp = mode.startswith("tcp")
        self.pan_speed_max = pan_speed_max
        self.tilt_speed_max = tilt_speed_max
        self.zoom_speed_max = zoom_speed_max
        self.seq = 0
        self.lock = threading.Lock()
        self.stats = {"sent": 0, "timeouts": 0, "errors": 0}
        self._buf = b""
        self.echo_seq = False
        if self.tcp:
            self.sock = socket.create_connection((host, port), timeout=max(timeout, 1.0))
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        else:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            lp = local_port if local_port is not None else (52381 if mode == "udp-52381" else 0)
            self.sock.bind(("", lp))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    # ------------------------------------------------------------------ baixo nível
    def _drain(self):
        self.sock.setblocking(False)
        try:
            while True:
                if self.tcp:
                    if not self.sock.recv(4096):
                        break
                else:
                    self.sock.recvfrom(4096)
        except (BlockingIOError, OSError):
            pass
        finally:
            self.sock.setblocking(True)
            self._buf = b""

    def _send(self, ptype: int, payload: bytes) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        frame = (struct.pack(">HHI", ptype, len(payload), self.seq) + payload) if self.sony else payload
        if self.tcp:
            self.sock.sendall(frame)
        else:
            self.sock.sendto(frame, (self.host, self.port))
        self.stats["sent"] += 1
        return self.seq

    def _split_raw(self, data):
        out = []
        while b"\xff" in data:
            i = data.index(b"\xff")
            out.append((None, None, data[:i + 1]))
            data = data[i + 1:]
        return out, data

    def _read_messages(self, remaining):
        """Lê da rede e devolve lista de (ptype, seq, mensagem VISCA)."""
        self.sock.settimeout(remaining)
        if self.tcp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ViscaError("conexão TCP fechada pela câmera")
            self._buf += chunk
            msgs = []
            if self.sony:
                while len(self._buf) >= 8:
                    ptype, plen, rseq = struct.unpack(">HHI", self._buf[:8])
                    if len(self._buf) < 8 + plen:
                        break
                    msgs.append((ptype, rseq, self._buf[8:8 + plen]))
                    self._buf = self._buf[8 + plen:]
            else:
                msgs, self._buf = self._split_raw(self._buf)
            return msgs
        data, _ = self.sock.recvfrom(4096)
        if self.sony:
            if len(data) < 8:
                return []
            ptype, plen, rseq = struct.unpack(">HHI", data[:8])
            return [(ptype, rseq, data[8:8 + plen])]
        msgs, _ = self._split_raw(data)
        return msgs

    def _wait(self, seq: int, inquiry_len: int = 0) -> bytes:
        """Espera a resposta. Comandos: ACK/completion. Inquiries: resposta com o
        tamanho esperado (aceita mesmo se a câmera não ecoar a sequência)."""
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.stats["timeouts"] += 1
                raise ViscaTimeout("sem resposta da câmera")
            try:
                msgs = self._read_messages(remaining)
            except socket.timeout:
                continue
            except ViscaError:
                raise
            except OSError as e:
                raise ViscaError(str(e))
            for ptype, rseq, msg in msgs:
                if ptype == PT_CONTROL_REPLY or len(msg) < 3:
                    continue
                kind = msg[1] & 0xF0
                same_seq = rseq is None or rseq == seq
                if kind == 0x60:
                    if same_seq:
                        self.stats["errors"] += 1
                        raise ViscaError("erro VISCA " + msg.hex(" "))
                    continue
                if inquiry_len:
                    if kind == 0x50 and len(msg) == inquiry_len:
                        if rseq is not None and rseq == seq:
                            self.echo_seq = True      # a câmera devolve a sequência: passa a exigir
                            return msg
                        if not self.echo_seq:
                            return msg                # câmera que não devolve a sequência: aceita pelo tamanho
                elif same_seq and kind in (0x40, 0x50):
                    return msg

    def command(self, msg: bytes, wait_ack: bool = True):
        with self.lock:
            self._drain()
            seq = self._send(PT_COMMAND, msg)
            if not wait_ack:
                return None
            try:
                return self._wait(seq)
            except ViscaTimeout:
                return None  # comando foi enviado; ACK perdido não é fatal

    def inquiry(self, msg: bytes, reply_len: int) -> bytes:
        with self.lock:
            self._drain()
            seq = self._send(PT_INQUIRY, msg)
            return self._wait(seq, inquiry_len=reply_len)

    def reset_sequence(self):
        if not self.sony:
            return
        with self.lock:
            self.seq = 0
            frame = struct.pack(">HHI", PT_CONTROL, 1, 0) + b"\x01"
            try:
                if self.tcp:
                    self.sock.sendall(frame)
                else:
                    self.sock.sendto(frame, (self.host, self.port))
            except OSError:
                pass
            time.sleep(0.05)
            self._drain()

    # ------------------------------------------------------------------ pan / tilt
    def pan_tilt_drive(self, pan_dir: int, tilt_dir: int, pan_speed: int = 1, tilt_speed: int = 1):
        """pan_dir: -1 esquerda, 0 parado, 1 direita | tilt_dir: 1 cima, -1 baixo, 0 parado."""
        ps = max(1, min(self.pan_speed_max, int(pan_speed)))
        ts = max(1, min(self.tilt_speed_max, int(tilt_speed)))
        px = {-1: 0x01, 1: 0x02, 0: 0x03}[pan_dir]
        tx = {1: 0x01, -1: 0x02, 0: 0x03}[tilt_dir]
        return self.command(bytes([0x81, 0x01, 0x06, 0x01, ps, ts, px, tx, 0xFF]))

    def pan_tilt_stop(self):
        return self.pan_tilt_drive(0, 0)

    def pan_tilt_absolute(self, pan: int, tilt: int, pan_speed: int = None, tilt_speed: int = None):
        ps = max(1, min(self.pan_speed_max, pan_speed or self.pan_speed_max))
        ts = max(1, min(self.tilt_speed_max, tilt_speed or self.tilt_speed_max))
        msg = bytes([0x81, 0x01, 0x06, 0x02, ps, ts]) + to_nibbles(pan) + to_nibbles(tilt) + b"\xFF"
        return self.command(msg)

    def home(self):
        return self.command(bytes([0x81, 0x01, 0x06, 0x04, 0xFF]))

    # ------------------------------------------------------------------ zoom / foco
    def zoom_drive(self, direction: int, speed: int = 3):
        """direction: 1 tele (aproxima), -1 wide (afasta), 0 parar. speed 0..7"""
        s = max(0, min(self.zoom_speed_max, int(speed)))
        if direction == 0:
            b = 0x00
        elif direction > 0:
            b = 0x20 | s
        else:
            b = 0x30 | s
        return self.command(bytes([0x81, 0x01, 0x04, 0x07, b, 0xFF]))

    def zoom_stop(self):
        return self.zoom_drive(0)

    def zoom_direct(self, position: int):
        return self.command(bytes([0x81, 0x01, 0x04, 0x47]) + to_nibbles(max(0, position)) + b"\xFF")

    def focus_auto(self, on: bool = True):
        return self.command(bytes([0x81, 0x01, 0x04, 0x38, 0x02 if on else 0x03, 0xFF]))

    def get_focus_auto(self):
        """True = foco automático ligado, False = manual."""
        r = self.inquiry(bytes([0x81, 0x09, 0x04, 0x38, 0xFF]), reply_len=4)
        return r[2] == 0x02

    def focus_one_push(self):
        return self.command(bytes([0x81, 0x01, 0x04, 0x18, 0x01, 0xFF]))

    # ------------------------------------------------------------------ presets nativos
    def preset_recall(self, n: int):
        return self.command(bytes([0x81, 0x01, 0x04, 0x3F, 0x02, n & 0x7F, 0xFF]))

    def preset_set(self, n: int):
        return self.command(bytes([0x81, 0x01, 0x04, 0x3F, 0x01, n & 0x7F, 0xFF]))

    # ------------------------------------------------------------------ inquiries
    def get_pan_tilt(self):
        r = self.inquiry(bytes([0x81, 0x09, 0x06, 0x12, 0xFF]), reply_len=11)
        return signed16(from_nibbles(r[2:6])), signed16(from_nibbles(r[6:10]))

    def get_zoom(self):
        r = self.inquiry(bytes([0x81, 0x09, 0x04, 0x47, 0xFF]), reply_len=7)
        return from_nibbles(r[2:6])


# ---------------------------------------------------------------------- autodetecção
CANDIDATES = [
    ("udp", 52381), ("udp-52381", 52381), ("tcp", 52381), ("tcp-raw", 52381),
    ("udp-raw", 52381), ("udp-raw", 1259), ("tcp-raw", 5678), ("tcp-raw", 1259),
    ("udp", 1259), ("tcp-raw", 5002),
]


def detect(host, port=52381, log=None, timeout=0.5):
    """Tenta as variações conhecidas de VISCA over IP e devolve (modo, porta)
    da primeira que responder a uma consulta de posição, ou None."""
    tried = []
    order = [(m, port) for m, _ in CANDIDATES if (m, port) not in tried]
    order += [c for c in CANDIDATES if c not in order]
    for mode, p in order:
        if (mode, p) in tried:
            continue
        tried.append((mode, p))
        v = None
        try:
            v = ViscaIP(host, p, timeout=timeout, mode=mode)
            v.reset_sequence()
            pt = v.get_pan_tilt()
            if log:
                log(f"  {ViscaIP.MODES[mode]} (porta {p}): RESPONDEU {pt}")
            return mode, p
        except (OSError, ViscaError) as e:
            if log:
                motivo = "sem resposta" if isinstance(e, (ViscaTimeout, socket.timeout)) else str(e)
                log(f"  {ViscaIP.MODES[mode]} (porta {p}): {motivo}")
        finally:
            if v:
                v.close()
    return None
