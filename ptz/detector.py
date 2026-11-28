"""
Detector de pessoas YOLOX-S (OpenCV Zoo, Apache 2.0) rodando no OpenCV DNN (CPU).
O modelo (~36 MB) é baixado automaticamente na primeira vez.
"""
import hashlib
import os
import time
import urllib.request

import cv2
import numpy as np

MODEL_NAME = "object_detection_yolox_2022nov.onnx"
MODEL_SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
MODEL_URLS = [
    "https://huggingface.co/opencv/object_detection_yolox/resolve/main/" + MODEL_NAME,
    "https://huggingface.co/opencv/opencv_zoo/resolve/main/models/object_detection_yolox/" + MODEL_NAME,
    "https://github.com/opencv/opencv_zoo/raw/main/models/object_detection_yolox/" + MODEL_NAME,
]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_model(folder, log=print):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, MODEL_NAME)
    if os.path.exists(path) and os.path.getsize(path) > 10_000_000:
        return path
    for url in MODEL_URLS:
        tmp = path + ".baixando"
        try:
            log(f"Baixando o modelo de detecção (36 MB) de {url.split('/')[2]}…")
            req = urllib.request.Request(url, headers={"User-Agent": "ptz-studio"})
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got, last = 0, 0
                while True:
                    chunk = r.read(1 << 18)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if total and got - last > total / 5:
                        last = got
                        log(f"  {got * 100 // total}%")
            digest = _sha256(tmp)
            if digest != MODEL_SHA256:
                log(f"  arquivo baixado não confere (sha256 {digest[:12]}…), tentando outra fonte")
                os.remove(tmp)
                continue
            os.replace(tmp, path)
            log("Modelo baixado e verificado.")
            return path
        except Exception as e:  # noqa
            log(f"  falhou: {e}")
            try:
                os.remove(tmp)
            except OSError:
                pass
    raise RuntimeError("não foi possível baixar o modelo de detecção")


class PersonDetector:
    def __init__(self, model_path, conf=0.40, nms=0.45, threads=6, auto_gpu=True, log=None):
        cv2.setNumThreads(threads)
        self.net = cv2.dnn.readNet(model_path)
        self.conf = conf
        self.nms = nms
        self.size = 640
        self.strides = [8, 16, 32]
        grids, strides = [], []
        for s in self.strides:
            n = self.size // s
            xv, yv = np.meshgrid(np.arange(n), np.arange(n))
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            strides.append(np.full((n * n, 1), s))
        self.grids = np.concatenate(grids, 0).astype(np.float32)
        self.expanded_strides = np.concatenate(strides, 0).astype(np.float32)
        self.last_ms = 0.0
        self.backend = "processador"
        if auto_gpu:
            self._pick_fastest(log or (lambda m: None))

    def _bench(self, runs=4):
        blob = np.zeros((1, 3, self.size, self.size), np.float32)
        self.net.setInput(blob)
        self.net.forward()                      # a 1ª execução compila/aquece; não conta
        t0 = time.perf_counter()
        for _ in range(runs):
            self.net.setInput(blob)
            self.net.forward()
        return (time.perf_counter() - t0) / runs * 1000

    def _pick_fastest(self, log):
        """Mede o detector no processador e na placa de vídeo (OpenCL, se houver) e fica com
        o mais rápido. Placa de vídeo livre = mais quadros por segundo e processador folgado."""
        try:
            cpu_ms = self._bench()
        except Exception:
            return
        best = ("processador", cv2.dnn.DNN_TARGET_CPU, cpu_ms)
        try:
            have_cl = cv2.ocl.haveOpenCL()
        except Exception:
            have_cl = False
        if have_cl:
            for name, target in (("placa de vídeo", cv2.dnn.DNN_TARGET_OPENCL),
                                 ("placa de vídeo (FP16)", cv2.dnn.DNN_TARGET_OPENCL_FP16)):
                try:
                    self.net.setPreferableTarget(target)
                    ms = self._bench()
                    if ms < best[2] * 0.85:
                        best = (name, target, ms)
                except Exception:
                    pass
        self.net.setPreferableTarget(best[1])
        self.backend = best[0]
        log(f"Detector de pessoas: {best[0]} ({best[2]:.0f} ms por quadro; processador {cpu_ms:.0f} ms).")

    def detect(self, frame):
        """Retorna [(x1, y1, x2, y2, score), ...] em pixels do quadro (só pessoas)."""
        t0 = time.perf_counter()
        h, w = frame.shape[:2]
        r = min(self.size / h, self.size / w)
        nw, nh = int(w * r), int(h * r)
        padded = np.full((self.size, self.size, 3), 114, dtype=np.uint8)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)       # o modelo do OpenCV Zoo usa RGB
        padded[:nh, :nw] = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = padded.transpose(2, 0, 1)[None].astype(np.float32)
        self.net.setInput(blob)
        out = self.net.forward()
        out = np.asarray(out).reshape(-1, 85)

        obj = out[:, 4]
        person = out[:, 5]                  # classe 0 = pessoa
        scores = obj * person
        keep = scores > self.conf
        if not np.any(keep):
            self.last_ms = (time.perf_counter() - t0) * 1000
            return []
        o = out[keep]
        g = self.grids[keep]
        st = self.expanded_strides[keep]
        cxcy = (o[:, :2] + g) * st
        wh = np.exp(o[:, 2:4]) * st
        sc = scores[keep]
        boxes = np.concatenate([cxcy - wh / 2, wh], 1) / r      # x, y, w, h no quadro original
        idx = cv2.dnn.NMSBoxes(boxes.tolist(), sc.tolist(), self.conf, self.nms)
        res = []
        for i in np.array(idx).flatten():
            x, y, bw, bh = boxes[i]
            x1, y1 = max(0.0, x), max(0.0, y)
            x2, y2 = min(w - 1.0, x + bw), min(h - 1.0, y + bh)
            if x2 - x1 > 4 and y2 - y1 > 8:
                res.append((float(x1), float(y1), float(x2), float(y2), float(sc[i])))
        self.last_ms = (time.perf_counter() - t0) * 1000
        return res
