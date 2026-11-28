"""
Vídeo da câmera por SRT (modo caller; a câmera fica em Listener), via PyAV.
Mesma interface do VideoSource (RTSP) e do NDISource.

Na NEOiD da igreja: srt://192.168.10.88:1600?streamid=r=1 (fluxo secundário, leve)
e streamid=r=0 (principal, 4K).
"""
import threading
import time

try:
    import av  # type: ignore
    HAVE_AV = True
except Exception:  # noqa
    av = None
    HAVE_AV = False

try:
    import cv2
except Exception:  # noqa
    cv2 = None


def srt_url(host, port=1600, stream=1, latency_ms=120):
    # latência no FFmpeg é em microssegundos
    return f"srt://{host}:{port}?streamid=r={stream}&mode=caller&latency={latency_ms * 1000}"


class SRTSource:
    def __init__(self, url=None, host=None, port=1600, stream=1, latency_ms=120, log=None, max_width=960):
        self.url = url or srt_url(host, port, stream, latency_ms)
        self.log = log or (lambda m: None)
        self.max_width = max_width
        self.frame = None
        self.frame_ts = 0.0
        self.frame_size = (0, 0)
        self.fps = 0.0
        self.running = False
        self.status = "parado"
        self.transport = "srt"

    def start(self):
        if not HAVE_AV:
            self.status = "PyAV não instalado"
            return False
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()
        return True

    def stop(self):
        self.running = False

    def latest(self):
        return self.frame, self.frame_ts

    def _loop(self):
        opts = {"fflags": "nobuffer", "flags": "low_delay", "probesize": "65536",
                "analyzeduration": "0", "max_delay": "0"}
        while self.running:
            self.status = "conectando ao SRT…"
            try:
                container = av.open(self.url, options=opts, timeout=6)
            except Exception as e:
                self.status = f"SRT indisponível: {e}"
                time.sleep(2)
                continue
            try:
                stream = container.streams.video[0]
                try:
                    stream.codec_context.flags |= av.codec.context.Flags.low_delay
                except Exception:
                    pass
                n, t0 = 0, time.monotonic()
                for frame in container.decode(stream):
                    if not self.running:
                        break
                    img = frame.to_ndarray(format="bgr24")
                    h, w = img.shape[:2]
                    self.frame_size = (w, h)
                    if w > self.max_width and cv2 is not None:
                        s = self.max_width / w
                        img = cv2.resize(img, (self.max_width, int(h * s)), interpolation=cv2.INTER_AREA)
                    self.frame = img
                    self.frame_ts = time.monotonic()
                    self.status = "ao vivo"
                    n += 1
                    if n >= 15:
                        now = time.monotonic()
                        self.fps = n / (now - t0)
                        n, t0 = 0, now
            except Exception as e:
                self.status = f"SRT caiu: {e}"
                time.sleep(1)
            finally:
                try:
                    container.close()
                except Exception:
                    pass
        self.status = "parado"
