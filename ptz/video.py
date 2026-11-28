"""
Vídeo da câmera via RTSP (OpenCV), com baixa latência.
Sempre guarda só o quadro mais recente (descarta atrasados).
"""
import os
import threading
import time

import re
import urllib.request

FF_OPTS = ("rtsp_transport;{t}|fflags;nobuffer+discardcorrupt|flags;low_delay|max_delay;0|"
           "reorder_queue_size;0|probesize;32768|analyzeduration;0|timeout;4000000")
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = FF_OPTS.format(t="tcp")

try:
    import cv2  # type: ignore
    HAVE_CV2 = True
except Exception:  # noqa
    cv2 = None
    HAVE_CV2 = False

# Caminhos RTSP comuns em câmeras Telycam / NEOiD e similares.
# O primeiro costuma ser o fluxo principal (4K); os outros, sub-fluxos leves.
RTSP_PATHS = ["/stream/sub", "/stream/main", "/2", "/1", "/live/av1", "/live/av0", "/stream2", "/stream1",
              "/ch1/sub", "/ch1/main", "/h264", "/0", "/live", ""]


def _soap(url, body):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
           f'<s:Body>{body}</s:Body></s:Envelope>')
    req = urllib.request.Request(url, data=env.encode(),
                                 headers={"Content-Type": "application/soap+xml; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=4) as r:
        return r.read().decode(errors="replace")


def onvif_stream_uris(host, port=8000):
    """Pergunta à câmera (ONVIF) os endereços RTSP. Sub-fluxo (leve) primeiro."""
    media = f"http://{host}:{port}/onvif/media_service"
    try:
        txt = _soap(f"http://{host}:{port}/onvif/device_service",
                    '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl"><Category>Media</Category></GetCapabilities>')
        m = re.search(r"<[^>]*Media>.*?<[^>]*XAddr>([^<]+)<", txt, re.S)
        if m:
            media = m.group(1)
    except Exception:
        pass
    uris = []
    try:
        txt = _soap(media, '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>')
        for tk in re.findall(r'Profiles[^>]*token="([^"]+)"', txt):
            t = _soap(media,
                      '<GetStreamUri xmlns="http://www.onvif.org/ver10/media/wsdl"><StreamSetup>'
                      '<Stream xmlns="http://www.onvif.org/ver10/schema">RTP-Unicast</Stream>'
                      '<Transport xmlns="http://www.onvif.org/ver10/schema"><Protocol>RTSP</Protocol></Transport>'
                      f'</StreamSetup><ProfileToken>{tk}</ProfileToken></GetStreamUri>')
            u = re.search(r"<[^>]*Uri>([^<]+)<", t)
            if u:
                uris.append(u.group(1).replace("&amp;", "&"))
    except Exception:
        pass
    uris.sort(key=lambda u: 0 if "sub" in u.lower() else 1)
    return uris


class VideoSource:
    def __init__(self, url=None, host=None, port=554, log=None, max_width=960, transport="tcp"):
        self.url = url
        self.transport = transport
        self.host = host
        self.port = port
        self.log = log or (lambda m: None)
        self.max_width = max_width
        self.frame = None          # último quadro (BGR, já reduzido)
        self.frame_ts = 0.0
        self.frame_size = (0, 0)   # tamanho original
        self.fps = 0.0
        self.running = False
        self.thread = None
        self.status = "parado"

    def _open(self, url, transport=None):
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = FF_OPTS.format(t=transport or self.transport)
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        if not cap.isOpened():
            cap.release()
            return None
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.release()
            return None
        return cap

    def detect_url(self):
        urls = onvif_stream_uris(self.host)
        if urls:
            self.log("  ONVIF informou: " + ", ".join(urls))
        for path in RTSP_PATHS:
            u = f"rtsp://{self.host}:{self.port}{path}"
            if u not in urls:
                urls.append(u)
        for url in urls[:6]:
            for transport in ("tcp", "udp"):
                self.log(f"  testando vídeo {url} ({transport.upper()}) …")
                cap = self._open(url, transport)
                if cap is not None:
                    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                    cap.release()
                    self.transport = transport
                    self.log(f"  vídeo OK: {url} via {transport.upper()} ({w}x{h})")
                    return url
        return None

    def start(self):
        if not HAVE_CV2:
            self.status = "OpenCV não instalado"
            return False
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.running = False

    def _loop(self):
        if not self.url:
            self.status = "procurando o vídeo…"
            self.url = self.detect_url()
            if not self.url:
                self.status = "vídeo RTSP não encontrado"
                self.log("Não encontrei o vídeo RTSP da câmera. Confira se o RTSP está ativo na página da câmera.")
                self.running = False
                return
        while self.running:
            self.status = "conectando ao vídeo…"
            cap = self._open(self.url)
            if cap is None:
                self.status = "sem vídeo — tentando de novo"
                time.sleep(2)
                continue
            self.status = "ao vivo"
            n, t0 = 0, time.monotonic()
            while self.running:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                h, w = frame.shape[:2]
                self.frame_size = (w, h)
                if w > self.max_width:
                    s = self.max_width / w
                    frame = cv2.resize(frame, (self.max_width, int(h * s)), interpolation=cv2.INTER_AREA)
                self.frame = frame
                self.frame_ts = time.monotonic()
                n += 1
                if n >= 15:
                    now = time.monotonic()
                    self.fps = n / (now - t0)
                    n, t0 = 0, now
            cap.release()
        self.status = "parado"

    def latest(self):
        return self.frame, self.frame_ts


def frame_to_ppm(frame, width, height):
    """Converte um quadro BGR em bytes PPM para tk.PhotoImage (sem Pillow)."""
    h, w = frame.shape[:2]
    scale = min(width / w, height / h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    img = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    header = f"P6 {nw} {nh} 255 ".encode()
    return header + rgb.tobytes(), nw, nh
