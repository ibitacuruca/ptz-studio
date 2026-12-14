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
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/object_detection_yolox/" + MODEL_NAME,
]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_model(folder, log=print):
    """YOLOX-S (36 MB), baixado na primeira vez."""
    return _download(folder, MODEL_NAME, MODEL_SHA256, MODEL_URLS, "36 MB", 10_000_000, log)


def _download(folder, name, sha256, urls, label, min_size, log=print):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    if os.path.exists(path) and os.path.getsize(path) > min_size:
        return path
    for url in urls:
        tmp = path + ".baixando"
        try:
            log(f"Baixando o modelo de detecção ({label}) de {url.split('/')[2]}…")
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
            if digest != sha256:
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
    def __init__(self, model_path, conf=0.40, nms=0.45, threads=6, size=640):
        cv2.setNumThreads(threads)
        self.net = cv2.dnn.readNet(model_path)
        self.conf = conf
        self.nms = nms
        self.size = int(size) // 32 * 32       # 640 (padrão); 416/320 = mais rápido, vê pior quem está longe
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


# ---------------------------------------------------------------------- NanoDet (leve)
NANODET_NAME = "object_detection_nanodet_2022nov.onnx"
NANODET_SHA256 = "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186"
NANODET_URLS = [
    "https://huggingface.co/opencv/object_detection_nanodet/resolve/main/" + NANODET_NAME,
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/object_detection_nanodet/" + NANODET_NAME,
]


def ensure_model_nanodet(folder, log=print):
    """NanoDet-Plus (OpenCV Zoo, Apache 2.0, ~4 MB), baixado na primeira vez."""
    return _download(folder, NANODET_NAME, NANODET_SHA256, NANODET_URLS, "4 MB", 3_000_000, log)


class NanoDetDetector:
    """Detector leve (NanoDet-Plus 416). Cerca de 10 vezes menos contas que o YOLOX-S 640:
    é o que dá para rodar em processadores fracos/sem AVX (servidor). Erra um pouco mais
    com pessoas pequenas/longe. Mesma interface do PersonDetector."""

    def __init__(self, model_path, conf=0.45, nms=0.45, threads=4):
        cv2.setNumThreads(threads)
        self.net = cv2.dnn.readNet(model_path)
        self.conf = conf
        self.nms = nms
        self.size = 416
        self.reg_max = 7
        self.project = np.arange(self.reg_max + 1, dtype=np.float32)
        self.mean = np.array([103.53, 116.28, 123.675], np.float32)
        self.std = np.array([57.375, 57.12, 58.395], np.float32)
        self.strides = (8, 16, 32)
        self.anchors = []
        for st in self.strides:
            n = int(np.ceil(self.size / st))
            xv, yv = np.meshgrid(np.arange(n) * st, np.arange(n) * st)
            self.anchors.append(np.column_stack((xv.flatten() + 0.5 * (st - 1), yv.flatten() + 0.5 * (st - 1)))
                                .astype(np.float32))
        self.out_names = self.net.getUnconnectedOutLayersNames()
        self.last_ms = 0.0

    def detect(self, frame):
        """Retorna [(x1, y1, x2, y2, score), ...] em pixels do quadro (só pessoas)."""
        t0 = time.perf_counter()
        h, w = frame.shape[:2]
        r = min(self.size / h, self.size / w)
        nw, nh = int(round(w * r)), int(round(h * r))
        top, left = (self.size - nh) // 2, (self.size - nw) // 2
        img = np.zeros((self.size, self.size, 3), np.uint8)
        img[top:top + nh, left:left + nw] = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)       # como na demonstração do OpenCV Zoo
        blob = cv2.dnn.blobFromImage((img.astype(np.float32) - self.mean) / self.std)
        self.net.setInput(blob)
        outs = self.net.forward(self.out_names)
        # saídas: 3 de classes (…, 80) e 3 de caixas (…, 32), de cada escala (8, 16, 32)
        cls_o = sorted([o for o in outs if o.shape[-1] == 80], key=lambda o: -o.size)
        reg_o = sorted([o for o in outs if o.shape[-1] == 4 * (self.reg_max + 1)], key=lambda o: -o.size)
        boxes, scores = [], []
        for st, cls, reg, anc in zip(self.strides, cls_o, reg_o, self.anchors):
            cls = cls.reshape(-1, cls.shape[-1])
            person = cls[:, 0]                              # classe 0 = pessoa
            keep = person > self.conf
            if not np.any(keep):
                continue
            reg = reg.reshape(-1, 4, self.reg_max + 1)[keep]
            e = np.exp(reg - reg.max(axis=2, keepdims=True))
            dist = (e / e.sum(axis=2, keepdims=True)) @ self.project * st
            a = anc[keep]
            x1 = a[:, 0] - dist[:, 0]
            y1 = a[:, 1] - dist[:, 1]
            x2 = a[:, 0] + dist[:, 2]
            y2 = a[:, 1] + dist[:, 3]
            boxes.append(np.column_stack((x1, y1, x2 - x1, y2 - y1)))
            scores.append(person[keep])
        res = []
        if boxes:
            b = np.concatenate(boxes)
            sc = np.concatenate(scores)
            idx = cv2.dnn.NMSBoxes(b.tolist(), sc.tolist(), self.conf, self.nms)
            for i in np.array(idx).flatten():
                x, y, bw, bh = b[i]
                x1 = max(0.0, (x - left) / r)
                y1 = max(0.0, (y - top) / r)
                x2 = min(w - 1.0, (x + bw - left) / r)
                y2 = min(h - 1.0, (y + bh - top) / r)
                if x2 - x1 > 4 and y2 - y1 > 8:
                    res.append((float(x1), float(y1), float(x2), float(y2), float(sc[i])))
        self.last_ms = (time.perf_counter() - t0) * 1000
        return res
