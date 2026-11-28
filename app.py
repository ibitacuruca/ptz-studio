"""
PTZ Studio — controle avançado para NEOiD NDI 4K PRO (VISCA over IP)
Fase 1: controle manual, presets de movimento gravados e por keyframes.
"""
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from ptz.camera import Camera
from ptz.calibration import Calibration, run_calibration
from ptz.motion import (EASINGS, Keyframe, MotionPreset, Player, PlayerSettings,
                        Recorder, keyframes_to_trajectory)
from ptz import storage, updater
from ptz.version import __version__
from ptz.video import VideoSource, HAVE_CV2, frame_to_ppm
if HAVE_CV2:
    from ptz.tracking import Tracker, TrackSettings, FovModel, FRAMINGS, calibrate_fov
else:
    FRAMINGS = {}

BG = "#23252b"
PANEL = "#2d3038"
FG = "#e6e6e6"
MUTED = "#9aa0aa"
ACCENT = "#7c4dff"
RED = "#e5484d"
GREEN = "#30a46c"
HOTKEYS = [""] + [f"F{i}" for i in range(1, 13)]


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = storage.load_config()
        self.cal = Calibration.load(storage.CALIB_FILE)
        self.presets = storage.load_presets()
        self.cam = None
        self.player = None
        self.recorder = None
        self.keyframes = []
        self.ui_queue = queue.Queue()
        self.calib_stop = None
        self.sim = None
        self._editing = None
        self.video = None
        self.tracker = None
        self.fov = FovModel.load(storage.FOV_FILE) if HAVE_CV2 else None
        self._img_geom = (0, 0, 1, 1)
        self._track_starting = False
        self.fov_stop = None
        self._last_frame_ts = 0
        self._photo = None

        root.title(f"PTZ Studio — NEOiD  (versão {__version__})")
        root.configure(bg=BG)
        root.geometry("1340x980")
        root.minsize(1100, 820)
        self._style()
        self._build()
        self._refresh_presets()
        self._bind_keys()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(30, self._process_queue)
        root.after(16, self._preview_loop)
        self.start_gamepad()
        self.log("Pronto. Informe o IP da câmera e clique em Conectar.")
        root.after(4000, lambda: self.check_update(quiet=True))
        if not self.cal.calibrated:
            self.log("Atenção: velocidades ainda não calibradas — rode 'Calibrar velocidades' "
                     "depois de conectar, para movimentos precisos.")

    # ================================================================== estilo
    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor="#444")
        s.configure("TFrame", background=BG)
        s.configure("Panel.TFrame", background=PANEL)
        s.configure("TLabelframe", background=PANEL, foreground=FG, bordercolor="#444")
        s.configure("TLabelframe.Label", background=PANEL, foreground=FG, font=("Segoe UI", 10, "bold"))
        s.configure("TLabel", background=PANEL, foreground=FG)
        s.configure("Top.TLabel", background=BG)
        s.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
        s.configure("TButton", background="#3a3e48", foreground=FG, padding=(8, 5), borderwidth=0)
        s.map("TButton", background=[("active", "#4a4f5c"), ("disabled", "#2a2c32")],
              foreground=[("disabled", "#666")])
        s.configure("Accent.TButton", background=ACCENT)
        s.map("Accent.TButton", background=[("active", "#9070ff")])
        s.configure("Rec.TButton", background=RED)
        s.map("Rec.TButton", background=[("active", "#ff6369")])
        s.configure("Jog.TButton", font=("Segoe UI", 14), padding=(10, 8))
        s.configure("TEntry", fieldbackground="#1c1e23", foreground=FG, insertcolor=FG)
        s.configure("TSpinbox", fieldbackground="#1c1e23", foreground=FG, arrowcolor=FG)
        s.configure("TCombobox", fieldbackground="#1c1e23", foreground=FG, arrowcolor=FG)
        s.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#1c1e23")
        s.configure("TCheckbutton", background=PANEL, foreground=FG, indicatorbackground="#1c1e23",
                    indicatorforeground=FG)
        s.map("TCheckbutton", background=[("active", PANEL)], foreground=[("active", FG)],
              indicatorbackground=[("selected", ACCENT), ("active", "#2a2c32")])
        s.map("TCombobox", fieldbackground=[("readonly", "#1c1e23")], foreground=[("readonly", FG)],
              selectbackground=[("readonly", "#1c1e23")], selectforeground=[("readonly", FG)],
              background=[("readonly", "#3a3e48")])
        s.map("TSpinbox", fieldbackground=[("readonly", "#1c1e23")])
        self.root.option_add("*TCombobox*Listbox.background", "#1c1e23")
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        s.configure("TScale", background=PANEL)

    # ================================================================== layout
    def _build(self):
        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="IP da câmera", style="Top.TLabel").pack(side="left")
        self.var_host = tk.StringVar(value=self.cfg["host"])
        ttk.Entry(top, textvariable=self.var_host, width=16).pack(side="left", padx=(6, 10))
        ttk.Label(top, text="Porta VISCA", style="Top.TLabel").pack(side="left")
        self.var_port = tk.StringVar(value=str(self.cfg["port"]))
        ttk.Entry(top, textvariable=self.var_port, width=7).pack(side="left", padx=(6, 10))
        self.btn_connect = ttk.Button(top, text="Conectar", style="Accent.TButton", command=self.toggle_connect)
        self.btn_connect.pack(side="left")
        ttk.Button(top, text="Usar simulador", command=self.start_simulator).pack(side="left", padx=6)
        self.btn_update = ttk.Button(top, text="Atualizar…", command=self.check_update)
        self.btn_update.pack(side="right", padx=(10, 0))
        self.lbl_status = tk.Label(top, text="● desconectado", bg=BG, fg=RED, font=("Segoe UI", 10, "bold"))
        self.lbl_status.pack(side="left", padx=12)
        self.lbl_pos = tk.Label(top, text="Pan —   Tilt —   Zoom —", bg=BG, fg=MUTED, font=("Consolas", 11))
        self.lbl_pos.pack(side="right")

        body = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.columnconfigure(2, weight=1)
        body.rowconfigure(1, weight=1)

        self._build_manual(body).grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 8))
        self._build_preview(body).grid(row=0, column=1, columnspan=2, sticky="nsew", pady=(0, 8))
        self._build_presets(body).grid(row=1, column=1, sticky="nsew", padx=(0, 8))
        self._build_keyframes(body).grid(row=1, column=2, sticky="nsew")

        bottom = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        bottom.pack(fill="x")
        self.txt_log = tk.Text(bottom, height=7, bg="#1c1e23", fg=MUTED, relief="flat",
                               font=("Consolas", 9), wrap="word")
        self.txt_log.pack(fill="x")

    def _build_preview(self, parent):
        f = ttk.LabelFrame(parent, text="Preview da câmera", padding=6)
        self.preview_w, self.preview_h = 640, 360
        left = ttk.Frame(f, style="Panel.TFrame")
        left.pack(side="left", anchor="n")
        holder = tk.Frame(left, bg="black", width=self.preview_w, height=self.preview_h)
        holder.pack()
        holder.pack_propagate(False)
        self.lbl_preview = tk.Label(holder, bg="black", fg=MUTED, font=("Segoe UI", 11),
                                    text="Conecte a câmera para ver o vídeo", cursor="crosshair")
        self.lbl_preview.pack(fill="both", expand=True)
        self.lbl_preview.bind("<Button-1>", self.on_preview_click)
        vrow = ttk.Frame(left, style="Panel.TFrame")
        vrow.pack(fill="x", pady=(4, 0))
        ttk.Label(vrow, text="Vídeo:").pack(side="left")
        self.var_vsource = tk.StringVar(value=self.cfg.get("video_source", "Automático"))
        vcb = ttk.Combobox(vrow, values=["Automático", "NDI", "RTSP"], textvariable=self.var_vsource,
                           state="readonly", width=11)
        vcb.pack(side="left", padx=(4, 8))
        vcb.bind("<<ComboboxSelected>>", lambda e: self.change_video_source())
        ttk.Label(vrow, text="Buffer").pack(side="left")
        self.var_vbuf = tk.IntVar(value=self.cfg.get("preview_buffer_ms", 100))

        def set_buf():
            try:
                ms = max(0, min(500, int(self.var_vbuf.get())))
            except (ValueError, tk.TclError):
                return
            self.cfg["preview_buffer_ms"] = ms
            if self.video is not None and hasattr(self.video, "buffer_s"):
                self.video.buffer_s = ms / 1000.0
        ttk.Spinbox(vrow, from_=0, to=500, increment=20, textvariable=self.var_vbuf, width=5,
                    command=set_buf).pack(side="left", padx=(4, 2))
        ttk.Label(vrow, text="ms").pack(side="left", padx=(0, 4))
        # automático (padrão): o programa mede os trancos do NDI e escolhe o buffer sozinho
        self.var_vbuf_auto = tk.BooleanVar(value=self.cfg.get("preview_buffer_auto", True))

        def set_buf_auto():
            on = bool(self.var_vbuf_auto.get())
            self.cfg["preview_buffer_auto"] = on
            if self.video is not None and hasattr(self.video, "buffer_auto"):
                self.video.buffer_auto = on
                if not on:
                    set_buf()
            storage.save_config(self.cfg)
        ttk.Checkbutton(vrow, text="auto", variable=self.var_vbuf_auto,
                        command=set_buf_auto).pack(side="left", padx=(0, 8))
        self.lbl_vstatus = ttk.Label(vrow, text="", style="Muted.TLabel")
        self.lbl_vstatus.pack(side="left")
        self._build_tracking(f).pack(side="left", fill="both", expand=True, padx=(10, 0))
        if not HAVE_CV2:
            self.lbl_preview.config(text="Para ver o vídeo, rode 'instalar_video.bat' na pasta do programa\n"
                                         "(instala o OpenCV) e abra o programa de novo.")
        return f

    def _build_tracking(self, parent):
        f = ttk.Frame(parent, style="Panel.TFrame")
        ttk.Label(f, text="Rastreio automático", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.btn_follow = ttk.Button(f, text="▶  Seguir pessoa", style="Accent.TButton", command=self.toggle_follow)
        self.btn_follow.pack(fill="x", pady=(6, 2))
        self.var_showdet = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Mostrar pessoas detectadas (sem mover)", variable=self.var_showdet,
                        command=self.toggle_show_detections).pack(anchor="w", pady=(2, 2))
        ttk.Button(f, text="Soltar alvo (escolher outro)", command=self.release_target).pack(fill="x", pady=2)
        ttk.Label(f, text="Enquadramento").pack(anchor="w", pady=(8, 0))
        self.var_framing = tk.StringVar(value=self.cfg.get("framing", "Americano (joelhos)"))
        cb = ttk.Combobox(f, values=list(FRAMINGS), textvariable=self.var_framing, state="readonly")
        cb.pack(fill="x")
        cb.bind("<<ComboboxSelected>>", lambda e: self._apply_track_settings())
        self.var_autozoom = tk.BooleanVar(value=self.cfg.get("auto_zoom", False))
        ttk.Checkbutton(f, text="Zoom automático", variable=self.var_autozoom,
                        command=self._apply_track_settings).pack(anchor="w", pady=(6, 0))
        ttk.Label(f, text="Zona morta (tolerância)").pack(anchor="w", pady=(6, 0))
        self.var_deadzone = tk.DoubleVar(value=self.cfg.get("deadzone", 0.08))
        ttk.Scale(f, from_=0.04, to=0.20, variable=self.var_deadzone, orient="horizontal",
                  command=lambda v: self._apply_track_settings()).pack(fill="x")
        ttk.Label(f, text="Resposta (lenta ↔ rápida)").pack(anchor="w", pady=(4, 0))
        self.var_gain = tk.DoubleVar(value=self.cfg.get("gain", 1.6))
        ttk.Scale(f, from_=0.5, to=3.5, variable=self.var_gain, orient="horizontal",
                  command=lambda v: self._apply_track_settings()).pack(fill="x")
        lat = ttk.Frame(f, style="Panel.TFrame")
        lat.pack(fill="x", pady=(6, 0))
        ttk.Label(lat, text="Atraso do vídeo (s)").pack(side="left")
        lat0 = self.fov.latency if (self.fov and self.fov.latency) else self.cfg.get("video_latency", 0.5)
        self.var_latency = tk.DoubleVar(value=round(lat0, 2))
        sp = ttk.Spinbox(lat, from_=0.0, to=1.5, increment=0.05, textvariable=self.var_latency, width=5,
                         command=self._apply_track_settings)
        sp.pack(side="right")
        self.btn_fov = ttk.Button(f, text="Calibrar campo de visão…", command=self.calibrate_fov)
        self.btn_fov.pack(fill="x", pady=(10, 2))
        self.lbl_track = ttk.Label(f, text="", style="Muted.TLabel", wraplength=230, justify="left")
        self.lbl_track.pack(anchor="w", pady=(4, 0))
        ttk.Label(f, text="Clique numa pessoa no preview para travar nela.\n"
                          "Clique num ponto vazio para apontar a câmera ali.",
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(6, 0))
        if not HAVE_CV2:
            self.btn_follow.config(state="disabled")
            self.btn_fov.config(state="disabled")
        return f

    def _apply_track_settings(self):
        if not HAVE_CV2:
            return
        try:
            lat = float(self.var_latency.get())
        except (ValueError, tk.TclError):
            lat = 0.5
        self.cfg.update(framing=self.var_framing.get(), auto_zoom=bool(self.var_autozoom.get()),
                        deadzone=round(float(self.var_deadzone.get()), 3),
                        gain=round(float(self.var_gain.get()), 2), video_latency=lat)
        if self.tracker:
            s = self.tracker.s
            s.framing = self.cfg["framing"]
            s.auto_zoom = self.cfg["auto_zoom"]
            s.deadzone_x = self.cfg["deadzone"]
            s.deadzone_y = self.cfg["deadzone"] * 1.25
            s.gain = self.cfg["gain"]
            s.video_latency = lat
            if not s.auto_zoom and self.cam:
                self._cam_call(lambda c: c.zoom(0, 0, force=True))

    def _ensure_tracker(self, then=None):
        """Carrega o detector (baixa o modelo na 1ª vez) e cria o rastreador."""
        if self.tracker:
            if then:
                then()
            return
        if self._track_starting:
            return
        if not (self.cam and (getattr(self, "track_video", None) or self.video)):
            messagebox.showinfo("PTZ Studio", "Conecte a câmera (com o vídeo aparecendo) primeiro.")
            return
        self._track_starting = True
        self.lbl_track.config(text="Carregando o detector de pessoas…")

        def work():
            try:
                from ptz.detector import ensure_model, PersonDetector
                path = ensure_model(storage.MODELS_DIR, log=lambda m: self.ui(lambda: self.log(m)))
                det = PersonDetector(path, auto_gpu=self.cfg.get("detector_gpu", True),
                                     log=lambda m: self.ui(lambda: self.log(m)))
                s = TrackSettings()
                tr = Tracker(self.cam, getattr(self, "track_video", None) or self.video, det, self.cal, self.fov, s,
                             log=lambda m: self.ui(lambda: self.log(m)))
                tr.log_path = os.path.join(storage.BASE, "rastreio_log.csv")
            except Exception as e:
                err = str(e)

                def fail():
                    self._track_starting = False
                    self.lbl_track.config(text="")
                    self.log(f"Não foi possível iniciar o rastreio: {err}")
                self.ui(fail)
                return

            def ok():
                self._track_starting = False
                self.tracker = tr
                self._apply_track_settings()
                tr.start()
                self.log("Detector de pessoas pronto.")
                if not self.fov.calibrated:
                    self.log("Dica: rode 'Calibrar campo de visão' uma vez — deixa o rastreio e o clique-para-apontar precisos.")
                if then:
                    then()
            self.ui(ok)

        threading.Thread(target=work, daemon=True).start()

    def toggle_show_detections(self):
        if self.var_showdet.get():
            self._ensure_tracker(lambda: self.log("Detecção ligada: as pessoas aparecem marcadas no preview."))

    def toggle_follow(self):
        if self.tracker and self.tracker.following:
            self.tracker.set_following(False)
            self.btn_follow.config(text="▶  Seguir pessoa")
            self.log("Rastreio pausado.")
            return

        def go():
            if self.player:
                self.player.stop()
            self.tracker.set_following(True)
            self.btn_follow.config(text="■  Parar de seguir")
            self.log("Rastreio ligado. Clique numa pessoa no preview para escolher quem seguir.")
        self._ensure_tracker(go)

    def pause_tracking(self, reason=""):
        if self.tracker and self.tracker.following:
            self.tracker.set_following(False)
            self.btn_follow.config(text="▶  Seguir pessoa")
            if reason:
                self.log(f"Rastreio pausado ({reason}).")

    def release_target(self):
        if self.tracker:
            self.tracker.release_target()
            self.log("Alvo solto. Clique em outra pessoa, ou o rastreio escolhe a mais próxima do centro.")

    def on_preview_click(self, event):
        if not (self.cam and self.video and self._photo):
            return
        ox, oy, iw, ih = self._img_geom
        x = (event.x - ox) / iw
        y = (event.y - oy) / ih
        if not (0 <= x <= 1 and 0 <= y <= 1):
            return
        if self.tracker and self.tracker.lock_at(x, y):
            self.log("Travado na pessoa selecionada.")
            if not self.tracker.following:
                self.toggle_follow()
            return
        if self.tracker and self.tracker.following:
            self.log("Nenhuma pessoa nesse ponto.")
            return
        # clique-para-apontar
        st = self.cam.get_state()
        pw, th = self.fov.at(st.zoom) if self.fov else (1000, 560)
        pan = st.pan + (x - 0.5) * pw
        tilt = st.tilt - (y - 0.5) * th
        self._cam_call(lambda c: c.goto(round(pan), round(tilt), None, pan_speed=10, tilt_speed=8))

    def calibrate_fov(self):
        tv = getattr(self, "track_video", None) or self.video
        if not (self.cam and tv and tv.status == "ao vivo"):
            messagebox.showinfo("PTZ Studio", "Conecte a câmera e espere o vídeo aparecer.")
            return
        if not messagebox.askyesno(
                "Calibrar campo de visão",
                "A câmera vai dar zoom em vários níveis e mexer um pouquinho em cada um, "
                "medindo quanto a imagem se desloca. Também mede o atraso do vídeo. Leva cerca de 2 a 3 minutos.\n\n"
                "Aponte para uma cena PARADA com detalhes (o palco vazio é ideal), "
                "sem ninguém passando, e com a câmera fora do ar.\n\nContinuar?"):
            return
        self.pause_tracking("calibração")
        self.fov_stop = threading.Event()
        self.btn_fov.config(state="disabled")

        def prog(frac, msg):
            self.ui(lambda: (self.progress.config(value=frac), self.lbl_track.config(text=msg)))

        def work():
            try:
                fov = calibrate_fov(self.cam, getattr(self, "track_video", None) or self.video, prog, self.fov_stop,
                                    log=lambda m: self.ui(lambda: self.log(m)))
            except Exception as e:
                fov = None
                err = str(e)
                self.ui(lambda: self.log(f"Erro: {err}"))

            def done():
                self.btn_fov.config(state="normal")
                self.progress.config(value=0)
                self.fov_stop = None
                if fov:
                    if getattr(self, "_track_kind", "rtsp") == "ndi" and fov.latency:
                        # o atraso medido é do NDI: guarda separado e mantém o do RTSP no arquivo do campo de visão
                        import json as _j
                        lat = self._latencies()
                        lat["ndi"] = round(fov.latency, 2)
                        _j.dump(lat, open(storage.LATENCY_FILE, "w", encoding="utf-8"), indent=2)
                        measured = fov.latency
                        fov.latency = self.fov.latency if self.fov else None
                        self.fov = fov
                        fov.save(storage.FOV_FILE)
                        fov_latency_msg = measured
                    else:
                        self.fov = fov
                        fov.save(storage.FOV_FILE)
                        fov_latency_msg = fov.latency
                    if self.tracker:
                        self.tracker.fov = fov
                    self.lbl_track.config(text="Campo de visão calibrado ✓")
                    if fov_latency_msg:
                        self.var_latency.set(round(fov_latency_msg, 2))
                        self._apply_track_settings()
                        self.log(f"Atraso do vídeo ({getattr(self, '_track_kind', 'rtsp').upper()}) "
                                 f"ajustado para {fov_latency_msg:.2f} s.")
                    self.log("Campo de visão salvo.")
                else:
                    self.lbl_track.config(text="Calibração do campo de visão não concluída")
            self.ui(done)

        threading.Thread(target=work, daemon=True).start()

    def _latencies(self):
        lat = {"rtsp": (self.fov.latency if (self.fov and self.fov.latency) else 0.6), "ndi": 0.25}
        try:
            import json as _j
            if os.path.exists(storage.LATENCY_FILE):
                d = _j.load(open(storage.LATENCY_FILE, encoding="utf-8"))
                lat["ndi"] = d.get("ndi", lat["ndi"])
                lat["rtsp"] = d.get("rtsp", lat["rtsp"])
        except Exception:
            pass
        return lat

    def _use_video(self, src, kind):
        """Fonte do PREVIEW. Sem fonte própria de rastreio, o rastreio usa a mesma."""
        if self.video and self.video is not src and self.video is not getattr(self, "track_video", None):
            self.video.stop()
        self.video = src
        self._video_kind = kind
        if getattr(self, "track_video", None) is None or getattr(self, "_track_kind", None) == kind:
            self._use_track_video(src, kind)

    def _use_track_video(self, src, kind):
        """Fonte do RASTREIO (e da calibração do campo de visão); ajusta o atraso para ela."""
        old = getattr(self, "track_video", None)
        if old is not None and old is not src and old is not self.video:
            old.stop()
        self.track_video = src
        self._track_kind = kind
        if self.tracker:
            self.tracker.video = src
        lat = self._latencies()[kind]
        self.var_latency.set(round(lat, 2))
        self._apply_track_settings()

    def start_video(self, host):
        if not HAVE_CV2:
            self.log("Preview desativado: OpenCV não instalado (rode instalar_video.bat).")
            return
        if self.video:
            self.video.stop()
        mode = self.var_vsource.get() if hasattr(self, "var_vsource") else "Automático"
        log = lambda m: self.ui(lambda: self.log(m))

        def start_rtsp():
            url = self.cfg.get("rtsp_url") if self.cfg.get("host") == host else None
            self.log("Abrindo o vídeo da câmera (RTSP)…")
            src = VideoSource(url=url, host=host, transport=self.cfg.get("rtsp_transport", "tcp"), log=log)
            self._use_video(src, "rtsp")
            src.start()

        self.track_video = None
        self._track_kind = None
        if mode == "RTSP":
            start_rtsp()
            return
        from ptz.ndi import NDISource, BANDWIDTH_HIGHEST
        # NDI em qualidade total: com o perfil Base no codificador da câmera ele ficou
        # fluido (0 pausas) e com ~0,3 s de atraso, contra ~0,6 s do RTSP
        src = NDISource(name=self.cfg.get("ndi_name"), host=host, log=log, bandwidth=BANDWIDTH_HIGHEST,
                        hw_accel=self.cfg.get("ndi_hwaccel", True),
                        max_width=640)
        src.buffer_s = self.cfg.get("preview_buffer_ms", 100) / 1000.0
        src.buffer_auto = self.cfg.get("preview_buffer_auto", True)
        self.log("Abrindo o vídeo da câmera (NDI)…")
        self._use_video(src, "ndi")
        src.start()

        def watch():
            import time as _t
            end = _t.monotonic() + 12
            while _t.monotonic() < end and src.status != "ao vivo" and src.running:
                if mode == "Automático" and src.not_found:
                    break                      # nem achou a câmera no NDI: não espera os 12 s
                _t.sleep(0.3)
            if src.status == "ao vivo":
                if src.name and self.cfg.get("ndi_name") != src.name:
                    self.cfg["ndi_name"] = src.name
                    storage.save_config(self.cfg)
                return
            st = src.status
            if mode == "Automático" and self.video is src:
                self.ui(lambda: (self.log(f"NDI não disponível ({st}); usando RTSP. "
                                          "Vou continuar procurando o NDI e volto para ele quando aparecer."),
                                 start_rtsp(), self._probe_ndi_later(host)))
            elif mode == "NDI" and self.video is src:
                self.ui(lambda: self.log(f"NDI não disponível ({st})."))
        threading.Thread(target=watch, daemon=True).start()

    def _probe_ndi_later(self, host):
        """No modo Automático, depois de cair para o RTSP, procura o NDI a cada 30 s e volta
        para ele quando a câmera aparecer (o NDI tem metade do atraso do RTSP)."""
        self._ndi_probe_gen = getattr(self, "_ndi_probe_gen", 0) + 1
        gen = self._ndi_probe_gen

        def probe():
            import time as _t
            from ptz.ndi import NDILib, pick_camera_source
            while True:
                _t.sleep(30)
                if gen != self._ndi_probe_gen or not self.cam or \
                        getattr(self, "_video_kind", None) != "rtsp" or \
                        self.var_vsource.get() != "Automático":
                    return
                try:
                    names = NDILib.get().find_sources(3.0, extra_ips=host)
                except Exception:
                    return
                if pick_camera_source(names, host):
                    self.ui(lambda: (self.log("NDI apareceu de novo: voltando para o NDI."),
                                     self.start_video(host)))
                    return
        threading.Thread(target=probe, daemon=True).start()

    # ================================================================== atualização
    def check_update(self, quiet=False):
        """Confere no GitHub se há versão nova. quiet=True (ao abrir): só avisa no registro."""
        def work():
            try:
                info = updater.check_latest()
            except PermissionError:
                if not quiet:
                    self.ui(lambda: self._update_fallback("Não consegui consultar as versões sem login. "
                                                          "Vou abrir a página de versões no navegador."))
                return
            except Exception as e:  # noqa
                if not quiet:
                    self.ui(lambda: messagebox.showwarning("Atualizar", f"Não consegui verificar agora ({e}).\n"
                                                           "Confira a internet e tente de novo."))
                return
            newer = updater.is_newer(info["version"])
            if quiet:
                if newer:
                    self.ui(lambda: (self.log(f"Nova versão {info['version']} disponível: clique em Atualizar…"),
                                     self.btn_update.configure(text=f"Atualizar para {info['version']}",
                                                               style="Accent.TButton")))
                return
            self.ui(lambda: self._offer_update(info, newer))
        threading.Thread(target=work, daemon=True).start()

    def _update_fallback(self, msg):
        messagebox.showinfo("Atualizar", msg)
        updater.open_page()

    def _offer_update(self, info, newer):
        if not newer:
            messagebox.showinfo("Atualizar", f"Você já está na versão mais nova ({__version__}).")
            return
        if not updater.is_installed() or not info["url"]:
            self._update_fallback(f"Versão {info['version']} disponível. Vou abrir a página para baixar.")
            return
        if self.player and self.player.playing or (self.tracker and self.tracker.following):
            messagebox.showwarning("Atualizar", "Pare o preset/rastreio antes de atualizar.")
            return
        if not messagebox.askyesno("Atualizar", f"Versão {info['version']} disponível (você tem {__version__}).\n\n"
                                   "Baixar e instalar agora? O programa vai fechar e abrir de novo sozinho. "
                                   "Presets e calibrações são mantidos.\n\nNão faça isso durante o culto."):
            return
        self.btn_update.configure(state="disabled", text="Baixando… 0%")

        def work():
            try:
                path = updater.download(info["url"], progress=lambda f: self.ui(
                    lambda: self.btn_update.configure(text=f"Baixando… {int(f * 100)}%")))
            except Exception as e:  # noqa
                self.ui(lambda: (self.btn_update.configure(state="normal", text="Atualizar…"),
                                 messagebox.showerror("Atualizar", f"O download falhou ({e}).")))
                return
            self.ui(lambda: (updater.run_installer(path), self._on_close()))
        threading.Thread(target=work, daemon=True).start()

    def change_video_source(self):
        self.cfg["video_source"] = self.var_vsource.get()
        storage.save_config(self.cfg)
        if self.cam:
            self.start_video(self.var_host.get().strip())

    def _update_preview(self):
        v = self.video
        if v is None:
            return
        # o preview não precisa de 60 quadros/s: limitar (padrão 30) libera o processador
        # para o NDI e para o rastreio. "preview_fps": 0 no config.json tira o limite.
        pfps = self.cfg.get("preview_fps", 30)
        now = time.monotonic()
        if pfps and now - getattr(self, "_last_preview_t", 0.0) < 1.0 / pfps - 0.004:
            return
        frame, ts = v.display_frame() if hasattr(v, "display_frame") else v.latest()
        if frame is not None and ts != self._last_frame_ts:
            self._last_preview_t = now
            self._last_frame_ts = ts
            if self.tracker:
                frame = self.tracker.draw_overlay(frame.copy())
            data, w, h = frame_to_ppm(frame, self.preview_w, self.preview_h)
            self._img_geom = ((self.preview_w - w) / 2, (self.preview_h - h) / 2, w, h)
            self._photo = tk.PhotoImage(data=data, format="PPM")
            self.lbl_preview.config(image=self._photo, text="")
            if getattr(self, "_video_kind", "rtsp") == "rtsp" and v.url and \
                    (self.cfg.get("rtsp_url"), self.cfg.get("rtsp_transport")) != (v.url, v.transport):
                self.cfg["rtsp_url"] = v.url
                self.cfg["rtsp_transport"] = v.transport
                storage.save_config(self.cfg)
        fw, fh = v.frame_size
        txt = v.status
        if v.status == "ao vivo":
            kind = getattr(self, "_video_kind", "rtsp").upper()
            tk_ = getattr(self, "_track_kind", None)
            tv = getattr(self, "track_video", None)
            if tv is not None and tv is not v and tk_:
                txt = (f"preview {kind} {v.fps:.0f} fps · rastreio {tk_.upper()} "
                       f"{'ao vivo' if tv.status == 'ao vivo' else tv.status} · atraso do rastreio "
                       f"~{float(self.var_latency.get()):.2f} s")
            else:
                txt = f"{kind} ao vivo · {fw}x{fh} · {v.fps:.0f} fps · atraso ~{float(self.var_latency.get()):.2f} s"
                if hasattr(v, "buffer_s") and v.buffer_s > 0:
                    txt += (f" (preview +{int(v.buffer_s * 1000)} ms de buffer"
                            f"{' automático' if getattr(v, 'buffer_auto', False) else ''})")
        self.lbl_vstatus.config(text=txt)
        if self.tracker and not self._track_starting and not self.fov_stop:
            t = self.tracker
            info = f"{t.status} · detector {t.det_fps:.0f} fps ({t.detector.last_ms:.0f} ms) · {len(t.detections)} pessoa(s)"
            if not t.following:
                info = (f"pausado · {len(t.detections)} pessoa(s) na imagem · "
                        f"detector {t.det_fps:.0f} fps ({t.detector.last_ms:.0f} ms)")
            self.lbl_track.config(text=info)

    def _build_manual(self, parent):
        f = ttk.LabelFrame(parent, text="Controle manual", padding=10)
        pad = ttk.Frame(f, style="Panel.TFrame")
        pad.pack(pady=(0, 10))
        arrows = [("↖", -1, 1), ("↑", 0, 1), ("↗", 1, 1),
                  ("←", -1, 0), ("■", 0, 0), ("→", 1, 0),
                  ("↙", -1, -1), ("↓", 0, -1), ("↘", 1, -1)]
        for i, (txt, pd, td) in enumerate(arrows):
            b = ttk.Button(pad, text=txt, width=3, style="Jog.TButton")
            b.grid(row=i // 3, column=i % 3, padx=2, pady=2)
            if pd == 0 and td == 0:
                b.configure(command=self.stop_all)
            else:
                b.bind("<ButtonPress-1>", lambda e, p=pd, t=td: self.jog(p, t))
                b.bind("<ButtonRelease-1>", lambda e: self.jog(0, 0))

        zf = ttk.Frame(f, style="Panel.TFrame")
        zf.pack(pady=(0, 10))
        for txt, d in (("Zoom −", -1), ("Zoom +", 1)):
            b = ttk.Button(zf, text=txt, width=9)
            b.pack(side="left", padx=3)
            b.bind("<ButtonPress-1>", lambda e, dd=d: self.jog_zoom(dd))
            b.bind("<ButtonRelease-1>", lambda e: self.jog_zoom(0))

        ttk.Label(f, text="Velocidade pan/tilt").pack(anchor="w")
        self.var_jog = tk.IntVar(value=self.cfg.get("jog_speed", 8))
        ttk.Scale(f, from_=1, to=24, variable=self.var_jog, orient="horizontal",
                  command=lambda v: self.var_jog.set(round(float(v)))).pack(fill="x")
        ttk.Label(f, textvariable=self.var_jog, style="Muted.TLabel").pack(anchor="e")
        ttk.Label(f, text="Velocidade zoom").pack(anchor="w")
        self.var_zspeed = tk.IntVar(value=self.cfg.get("zoom_speed", 3))
        ttk.Scale(f, from_=0, to=7, variable=self.var_zspeed, orient="horizontal",
                  command=lambda v: self.var_zspeed.set(round(float(v)))).pack(fill="x")
        ttk.Label(f, textvariable=self.var_zspeed, style="Muted.TLabel").pack(anchor="e")

        ttk.Button(f, text="Home (centro)", command=lambda: self._cam_call(lambda c: c.home())).pack(fill="x", pady=(8, 2))
        ttk.Button(f, text="Foco: um toque", command=lambda: self._cam_call(lambda c: c.visca.focus_one_push())).pack(fill="x", pady=2)
        ttk.Button(f, text="Ajustes de imagem…", style="Accent.TButton", command=self.open_image_window).pack(fill="x", pady=(6, 2))
        ttk.Button(f, text="PARAR TUDO  (Esc)", style="Rec.TButton", command=self.stop_all).pack(fill="x", pady=(8, 2))

        ttk.Separator(f).pack(fill="x", pady=10)
        self.btn_calib = ttk.Button(f, text="Calibrar velocidades…", command=self.calibrate)
        self.btn_calib.pack(fill="x")
        self.lbl_calib = ttk.Label(f, text=("Calibrado ✓" if self.cal.calibrated else "Não calibrado"),
                                   style="Muted.TLabel")
        self.lbl_calib.pack(anchor="w", pady=(4, 0))
        ttk.Separator(f).pack(fill="x", pady=10)
        self.lbl_pad = ttk.Label(f, text="Controle: procurando…", style="Muted.TLabel", wraplength=200)
        self.lbl_pad.pack(anchor="w")
        pf = ttk.Frame(f, style="Panel.TFrame")
        pf.pack(fill="x", pady=(4, 0))
        ttk.Button(pf, text="Configurar…", command=self.open_pad_wizard).pack(side="left", fill="x", expand=True)
        ttk.Button(pf, text="Sensibilidade…", command=self.open_pad_sensitivity).pack(side="left", fill="x",
                                                                                 expand=True, padx=(4, 0))
        ttk.Label(f, text="Mouse: segure as setas.\nTeclado: F1–F12 tocam presets.",
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(12, 0))
        return f

    def _build_presets(self, parent):
        f = ttk.LabelFrame(parent, text="Presets de movimento", padding=10)
        rec = ttk.Frame(f, style="Panel.TFrame")
        rec.pack(fill="x", pady=(0, 8))
        self.btn_rec = ttk.Button(rec, text="●  Gravar movimento", style="Rec.TButton", command=self.toggle_record)
        self.btn_rec.pack(side="left")
        ttk.Label(rec, text="  suavização").pack(side="left")
        self.var_smooth = tk.DoubleVar(value=0.25)
        ttk.Spinbox(rec, from_=0.0, to=1.5, increment=0.05, textvariable=self.var_smooth, width=5).pack(side="left", padx=4)
        ttk.Label(rec, text="s", style="Muted.TLabel").pack(side="left")
        ttk.Label(f, text="Grave movendo a câmera pelo controle NEOiD ou pelos botões ao lado.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))

        self.lst_presets = tk.Listbox(f, bg="#1c1e23", fg=FG, selectbackground=ACCENT, relief="flat",
                                      font=("Segoe UI", 10), activestyle="none", height=8)
        self.lst_presets.pack(fill="both", expand=True)
        self.lst_presets.bind("<Double-Button-1>", lambda e: self.play_selected())

        ctl = ttk.Frame(f, style="Panel.TFrame")
        ctl.pack(fill="x", pady=(8, 0))
        ttk.Button(ctl, text="▶ Reproduzir", style="Accent.TButton", command=self.play_selected).pack(side="left")
        ttk.Button(ctl, text="■ Parar", command=self.stop_all).pack(side="left", padx=4)
        ttk.Label(ctl, text="  velocidade").pack(side="left")
        self.var_pspeed = tk.DoubleVar(value=1.0)
        ttk.Spinbox(ctl, from_=0.25, to=3.0, increment=0.25, textvariable=self.var_pspeed, width=5).pack(side="left", padx=4)
        ttk.Label(ctl, text="×", style="Muted.TLabel").pack(side="left")

        self.progress = ttk.Progressbar(f, mode="determinate", maximum=1.0)
        self.progress.pack(fill="x", pady=8)

        ed = ttk.Frame(f, style="Panel.TFrame")
        ed.pack(fill="x")
        ttk.Button(ed, text="Ir para início", command=self.goto_preset_start).pack(side="left")
        ttk.Button(ed, text="Renomear", command=self.rename_preset).pack(side="left", padx=4)
        ttk.Button(ed, text="Atalho…", command=self.set_hotkey).pack(side="left")
        ttk.Button(ed, text="Editar keyframes", command=self.edit_keyframe_preset).pack(side="left", padx=4)
        ttk.Button(ed, text="Excluir", command=self.delete_preset).pack(side="right")
        return f

    def _build_keyframes(self, parent):
        f = ttk.LabelFrame(parent, text="Montar movimento por keyframes", padding=10)
        ttk.Label(f, text="Posicione a câmera e adicione cada ponto do trajeto.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        opts = ttk.Frame(f, style="Panel.TFrame")
        opts.pack(fill="x", pady=(0, 6))
        ttk.Label(opts, text="Duração (s)").grid(row=0, column=0, sticky="w")
        self.var_kdur = tk.DoubleVar(value=3.0)
        ttk.Spinbox(opts, from_=0.2, to=120, increment=0.5, textvariable=self.var_kdur, width=6).grid(row=0, column=1, padx=4)
        ttk.Label(opts, text="Curva").grid(row=0, column=2, sticky="w", padx=(8, 0))
        self.var_kease = tk.StringVar(value="suave")
        ttk.Combobox(opts, values=list(EASINGS), textvariable=self.var_kease, width=12, state="readonly").grid(row=0, column=3, padx=4)
        ttk.Label(opts, text="Pausa (s)").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.var_khold = tk.DoubleVar(value=0.0)
        ttk.Spinbox(opts, from_=0, to=60, increment=0.5, textvariable=self.var_khold, width=6).grid(row=1, column=1, padx=4, pady=(4, 0))

        b = ttk.Frame(f, style="Panel.TFrame")
        b.pack(fill="x", pady=(0, 6))
        ttk.Button(b, text="+ Adicionar posição atual", style="Accent.TButton", command=self.add_keyframe).pack(side="left")
        ttk.Button(b, text="Aplicar ao selecionado", command=self.update_keyframe).pack(side="left", padx=4)

        self.lst_kf = tk.Listbox(f, bg="#1c1e23", fg=FG, selectbackground=ACCENT, relief="flat",
                                 font=("Consolas", 9), activestyle="none", height=8)
        self.lst_kf.pack(fill="both", expand=True)
        self.lst_kf.bind("<Double-Button-1>", lambda e: self.goto_keyframe())

        b2 = ttk.Frame(f, style="Panel.TFrame")
        b2.pack(fill="x", pady=(6, 0))
        ttk.Button(b2, text="Ir para", command=self.goto_keyframe).pack(side="left")
        ttk.Button(b2, text="↑", width=3, command=lambda: self.move_keyframe(-1)).pack(side="left", padx=(4, 0))
        ttk.Button(b2, text="↓", width=3, command=lambda: self.move_keyframe(1)).pack(side="left")
        ttk.Button(b2, text="Remover", command=self.remove_keyframe).pack(side="left", padx=4)
        ttk.Button(b2, text="Limpar", command=self.clear_keyframes).pack(side="right")

        b3 = ttk.Frame(f, style="Panel.TFrame")
        b3.pack(fill="x", pady=(8, 0))
        ttk.Button(b3, text="▶ Testar", command=self.test_keyframes).pack(side="left")
        ttk.Button(b3, text="Salvar como preset", style="Accent.TButton", command=self.save_keyframes).pack(side="right")
        self.lbl_kf_total = ttk.Label(f, text="", style="Muted.TLabel")
        self.lbl_kf_total.pack(anchor="w", pady=(6, 0))
        return f

    def _bind_keys(self):
        self.root.bind("<Escape>", lambda e: self.stop_all())
        for i in range(1, 13):
            self.root.bind(f"<F{i}>", lambda e, k=f"F{i}": self.play_hotkey(k))

    # ================================================================== utilitários
    def log(self, msg):
        ts = time.strftime("%H:%M:%S")
        self.txt_log.insert("end", f"[{ts}] {msg}\n")
        self.txt_log.see("end")

    def ui(self, fn):
        """Agenda fn() na thread da interface."""
        self.ui_queue.put(fn)

    def _process_queue(self):
        try:
            while True:
                self.ui_queue.get_nowait()()
        except queue.Empty:
            pass
        if self.cam:
            st = self.cam.get_state()
            if st.ok:
                self.lbl_pos.config(text=f"Pan {st.pan:6d}   Tilt {st.tilt:6d}   Zoom {st.zoom:6d}")
            if self.cam.connected:
                self.lbl_status.config(text="● conectado", fg=GREEN)
            else:
                self.lbl_status.config(text="● sem resposta", fg=RED)
        self.root.after(40, self._process_queue)

    def _preview_loop(self):
        try:
            self._update_preview()
        except Exception:
            pass
        self.root.after(15, self._preview_loop)

    def _need_cam(self):
        if not self.cam:
            messagebox.showinfo("PTZ Studio", "Conecte a câmera primeiro.")
            return False
        return True

    def _cam_call(self, fn):
        if not self._need_cam():
            return
        threading.Thread(target=lambda: self._safe(fn, self.cam), daemon=True).start()

    def _safe(self, fn, *a):
        try:
            fn(*a)
        except Exception as e:
            self.ui(lambda: self.log(f"Erro: {e}"))

    # ================================================================== conexão
    def toggle_connect(self):
        if self.cam:
            self.stop_all()
            self.cam.close()
            self.cam = None
            self.player = None
            if self.tracker:
                self.tracker.stop()
                self.tracker = None
                self.btn_follow.config(text="▶  Seguir pessoa")
            if getattr(self, "track_video", None):
                self.track_video.stop()
                self.track_video = None
            if self.video:
                self.video.stop()
                self.video = None
                self._photo = None
                self.lbl_preview.config(image="", text="Conecte a câmera para ver o vídeo")
            self.btn_connect.config(text="Conectar")
            self.lbl_status.config(text="● desconectado", fg=RED)
            self.log("Desconectado.")
            return
        host = self.var_host.get().strip()
        try:
            port = int(self.var_port.get())
        except ValueError:
            messagebox.showerror("PTZ Studio", "Porta inválida.")
            return
        self.log(f"Conectando em {host}:{port}…")

        mode = self.cfg.get("mode", "auto") if (host, port) == (self.cfg.get("host"), self.cfg.get("port")) else "auto"

        def work():
            cam = Camera(host, port, mode=mode, log=lambda m: self.ui(lambda: self.log(m)))
            ok = cam.connect()

            def done():
                if ok:
                    self.cam = cam
                    self.player = Player(cam, self.cal, PlayerSettings())
                    self.recorder = Recorder(cam)
                    self.btn_connect.config(text="Desconectar")
                    self.cfg.update(host=host, port=cam.port, mode=cam.mode)
                    self.var_port.set(str(cam.port))
                    storage.save_config(self.cfg)
                    self.log(f"Conectado ({cam.visca.MODES[cam.mode]}, porta {cam.port}). "
                             "A posição da câmera aparece no canto superior direito.")
                    self.start_video(host)
                else:
                    cam.close()
                    self.log(f"Falha ao conectar: {cam.last_error}.")
                    self.log("Verifique: (1) firewall do Windows — permita o Python em redes privadas e públicas; "
                             "(2) PC na rede 192.168.10.x; (3) nenhum outro programa usando a porta 52381.")
            self.ui(done)

        threading.Thread(target=work, daemon=True).start()

    def start_simulator(self):
        if self.sim:
            self.log("Simulador já está rodando em 127.0.0.1:52381.")
            return
        from ptz.sim_camera import SimCamera
        try:
            self.sim = SimCamera("127.0.0.1", 52381)
        except OSError as e:
            self.log(f"Não foi possível iniciar o simulador: {e}")
            return
        threading.Thread(target=self.sim.serve, daemon=True).start()
        self.var_host.set("127.0.0.1")
        self.var_port.set("52381")
        self.log("Simulador iniciado (câmera virtual). Clique em Conectar para testar sem a câmera real.")

    # ================================================================== manual
    def jog(self, pan_dir, tilt_dir):
        if not self.cam:
            return
        if self.player and self.player.playing and (pan_dir or tilt_dir):
            self.player.stop()
        if pan_dir or tilt_dir:
            self.pause_tracking("controle manual")
        sp = int(self.var_jog.get())
        ts = max(1, min(20, round(sp * 20 / 24)))
        self._cam_call(lambda c: c.drive(pan_dir, tilt_dir, sp, ts, force=True))

    def jog_zoom(self, d):
        if not self.cam:
            return
        z = int(self.var_zspeed.get())
        self._cam_call(lambda c: c.zoom(d, z, force=True))

    def stop_all(self):
        self.pause_tracking("parar tudo")
        if self.fov_stop:
            self.fov_stop.set()
        if self.player:
            self.player.stop()
        if self.calib_stop:
            self.calib_stop.set()
        if self.cam:
            self._cam_call(lambda c: c.stop_all())

    # ================================================================== controle de videogame
    def start_gamepad(self):
        from ptz import gamepad as gp
        self.gp = gp
        self.pad = None
        self.pad_map = None
        self.pad_rest = {}
        self._pad_moving = False
        self._pad_zooming = False
        self._pad_prev_buttons = set()
        self._pad_wizard = None
        self._pad_live = None
        self.pad_settings = gp.load_settings(storage.GAMEPAD_FILE)
        threading.Thread(target=self._pad_loop, daemon=True).start()

    def _pad_open(self):
        gp = self.gp
        pad = gp.open_gamepad()
        if pad is None:
            return False
        first = pad.read()
        if first is None:
            return False
        self.pad = pad
        self.pad_map = gp.load_mapping(storage.GAMEPAD_FILE, pad.kind)
        self.pad_rest = dict(first[0])          # posição de repouso (eixos parados)
        self._pad_prev_buttons = set(first[1])
        name = pad.name
        self.ui(lambda: (self.lbl_pad.config(text=f"Controle: {name} ✓"),
                         self.log(f"Controle de videogame conectado: {name}.")))
        return True

    def pad_axes_rel(self, axes):
        """Eixos relativos ao repouso: direcionais em −1..1, gatilhos (repouso numa ponta) em 0..1."""
        rel = {}
        for k, v in axes.items():
            r = self.pad_rest.get(k, 0.0)
            if abs(r) > 0.7:                     # eixo que descansa numa ponta (gatilho)
                rel[k] = abs(v - r) / 2.0
            else:
                rel[k] = v - r
        return rel

    def _pad_loop(self):
        import time as _t
        last_try = 0.0
        while True:
            if self.pad is None:
                if _t.monotonic() - last_try > 2.0:
                    last_try = _t.monotonic()
                    try:
                        if not self._pad_open():
                            self.ui(lambda: self.lbl_pad.config(text="Controle: não encontrado"))
                    except Exception:
                        pass
                _t.sleep(0.2)
                continue
            try:
                st = self.pad.read()
            except Exception:
                st = None
            if st is None:
                self.pad = None
                self.ui(lambda: (self.lbl_pad.config(text="Controle: desconectado"),
                                 self.log("Controle de videogame desconectado.")))
                continue
            axes, buttons = st
            rel = self.pad_axes_rel(axes)
            if self._pad_live is not None:
                self._pad_live(rel, buttons)
            if self._pad_wizard is not None:
                self._pad_wizard(rel, buttons)
            else:
                try:
                    self._pad_apply(rel, buttons)
                except Exception as e:
                    err = str(e)
                    self.ui(lambda: self.log(f"Erro no controle: {err}"))
            self._pad_prev_buttons = set(buttons)
            _t.sleep(1 / 30)

    def _pad_apply(self, rel, buttons):
        gp, m = self.gp, self.pad_map
        pressed = buttons - self._pad_prev_buttons
        # ---- botões (na hora em que são apertados)
        acts = {"follow": self.toggle_follow, "stop": self.stop_all, "record": self.toggle_record,
                "focus": lambda: self._cam_call(lambda c: c.visca.focus_one_push()),
                "home": lambda: self._cam_call(lambda c: c.home())}
        for i in range(4):
            acts[f"preset{i + 1}"] = (lambda i=i: self.play_preset_index(i))
        for key, fn in acts.items():
            if m.get(key) and m[key] in pressed:
                self.ui(fn)
        if not self.cam:
            return
        # ---- pan/tilt proporcionais (sensibilidade configurável)
        ps = self.pad_settings
        dzn, ex = ps["deadzone"], ps["expo"]
        pan = gp.shape(gp.axis_value(rel, m.get("pan")), dzn, ex)
        tilt = gp.shape(gp.axis_value(rel, m.get("tilt")), dzn, ex)
        if ps.get("invert_tilt"):
            tilt = -tilt
        if pan or tilt:
            if not self._pad_moving:
                self._pad_moving = True
                self.ui(lambda: (self.pause_tracking("controle de videogame"),
                                 self.player.stop() if self.player else None))
            v = self.cam.visca
            pl = max(1, round(v.pan_speed_max * ps["max_pt"] * abs(pan))) if pan else 1
            tl = max(1, round(v.tilt_speed_max * ps["max_pt"] * abs(tilt))) if tilt else 1
            self.cam.drive((pan > 0) - (pan < 0), (tilt > 0) - (tilt < 0), pl, tl)
        elif self._pad_moving:
            self._pad_moving = False
            self.cam.drive(0, 0, 1, 1, force=True)
        # ---- zoom: eixo, gatilhos ou botões
        z = gp.shape(gp.axis_value(rel, m.get("zoom")), deadzone=max(dzn, 0.15), expo=max(1.0, ex - 0.3))
        if m.get("zoom_trig_in") or m.get("zoom_trig_out"):
            zt = rel.get(m.get("zoom_trig_in"), 0.0) - rel.get(m.get("zoom_trig_out"), 0.0)
            if abs(zt) > 0.1 and abs(zt) > abs(z):
                z = gp.shape(zt, deadzone=0.1, expo=1.5)
        if m.get("zoom_in") in buttons:
            z = max(z, (int(self.var_zspeed.get()) + 1) / 8)
        if m.get("zoom_out") in buttons:
            z = min(z, -(int(self.var_zspeed.get()) + 1) / 8)
        if z:
            self._pad_zooming = True
            self.cam.zoom(1 if z > 0 else -1, min(7, int(round(7 * ps["max_zoom"] * abs(z)))))
        elif self._pad_zooming:
            self._pad_zooming = False
            self.cam.zoom(0, 0, force=True)

    def play_preset_index(self, i):
        if i < len(self.presets):
            self.play_preset(self.presets[i])
        else:
            self.log(f"Não há preset {i + 1} na lista.")

    def open_pad_sensitivity(self):
        gp = self.gp
        win = tk.Toplevel(self.root, bg=PANEL, padx=18, pady=14)
        win.title("Sensibilidade do controle")
        win.geometry("520x430")
        win.transient(self.root)
        ps = self.pad_settings
        vars_ = {}

        def row(label, key, lo, hi, fmt, hint):
            ttk.Label(win, text=label, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(8, 0))
            fr = ttk.Frame(win, style="Panel.TFrame")
            fr.pack(fill="x")
            var = tk.DoubleVar(value=ps[key])
            val = ttk.Label(fr, text=fmt(ps[key]), style="Muted.TLabel", width=14)

            def moved(v, key=key, var=var, val=val, fmt=fmt):
                ps[key] = round(float(v), 3)
                val.config(text=fmt(ps[key]))
                save()
            ttk.Scale(fr, from_=lo, to=hi, variable=var, orient="horizontal", command=moved).pack(
                side="left", fill="x", expand=True)
            val.pack(side="left", padx=(8, 0))
            ttk.Label(win, text=hint, style="Muted.TLabel").pack(anchor="w")
            vars_[key] = var

        pending = {}

        def save():
            if "id" in pending:
                win.after_cancel(pending["id"])
            pending["id"] = win.after(400, lambda: gp.save_settings(storage.GAMEPAD_FILE, ps))

        row("Zona morta", "deadzone", 0.02, 0.40, lambda v: f"{v * 100:.0f}% do curso",
            "Quanto o analógico precisa sair do centro para começar a mover.")
        row("Curva de resposta", "expo", 1.0, 3.0, lambda v: "linear" if v < 1.1 else f"fina ({v:.1f})",
            "Mais fina = movimentos lentos e precisos perto do centro; rápido só no fim do curso.")
        row("Velocidade máxima de pan/tilt", "max_pt", 0.1, 1.0, lambda v: f"{v * 100:.0f}%",
            "Limite com o analógico todo empurrado.")
        row("Velocidade máxima de zoom", "max_zoom", 0.1, 1.0, lambda v: f"{v * 100:.0f}%",
            "Limite do zoom pelo controle.")
        inv = tk.BooleanVar(value=ps.get("invert_tilt", False))

        def toggle_inv():
            ps["invert_tilt"] = bool(inv.get())
            save()
        ttk.Checkbutton(win, text="Inverter tilt (empurrar para cima abaixa a câmera)", variable=inv,
                        command=toggle_inv).pack(anchor="w", pady=(10, 0))
        live = ttk.Label(win, text="Mexa o analógico para ver a velocidade resultante.", style="Top.TLabel")
        live.configure(background=PANEL)
        live.pack(anchor="w", pady=(12, 0))

        def on_live(rel, buttons):
            if self.pad_map is None:
                return
            pan = gp.shape(gp.axis_value(rel, self.pad_map.get("pan")), ps["deadzone"], ps["expo"])
            tilt = gp.shape(gp.axis_value(rel, self.pad_map.get("tilt")), ps["deadzone"], ps["expo"])
            pmax = self.cam.visca.pan_speed_max if self.cam else 24
            tmax = self.cam.visca.tilt_speed_max if self.cam else 20
            pl = max(1, round(pmax * ps["max_pt"] * abs(pan))) if pan else 0
            tl = max(1, round(tmax * ps["max_pt"] * abs(tilt))) if tilt else 0
            txt = f"Agora: pan nível {pl} de {pmax} · tilt nível {tl} de {tmax}"
            self.ui(lambda: live.config(text=txt) if win.winfo_exists() else None)

        def close():
            self._pad_live = None
            gp.save_settings(storage.GAMEPAD_FILE, ps)
            win.destroy()

        def restore():
            for k, v in gp.DEFAULT_SETTINGS.items():
                ps[k] = v
                if k in vars_:
                    vars_[k].set(v)
            inv.set(ps["invert_tilt"])
            gp.save_settings(storage.GAMEPAD_FILE, ps)
            close()
            self.open_pad_sensitivity()

        btns = ttk.Frame(win, style="Panel.TFrame")
        btns.pack(side="bottom", fill="x")
        ttk.Button(btns, text="Restaurar padrão", command=restore).pack(side="left")
        ttk.Button(btns, text="Fechar", style="Accent.TButton", command=close).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", close)
        self._pad_live = on_live

    def open_pad_wizard(self):
        if self.pad is None:
            messagebox.showinfo("Controle", "Nenhum controle encontrado. Conecte o controle USB e espere "
                                            "alguns segundos (o programa procura sozinho).")
            return
        gp = self.gp
        win = tk.Toplevel(self.root, bg=PANEL, padx=18, pady=16)
        win.title("Configurar controle")
        win.geometry("560x300")
        win.transient(self.root)
        ttk.Label(win, text=f"Controle: {self.pad.name}", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        step_lbl = ttk.Label(win, text="", font=("Segoe UI", 12), wraplength=520, justify="left")
        step_lbl.pack(anchor="w", pady=(14, 6))
        live = ttk.Label(win, text="", style="Muted.TLabel")
        live.pack(anchor="w")
        prog = ttk.Label(win, text="", style="Muted.TLabel")
        prog.pack(anchor="w", pady=(6, 0))
        btns = ttk.Frame(win, style="Panel.TFrame")
        btns.pack(side="bottom", fill="x")
        new_map = dict(self.pad_map)
        state = {"i": 0, "wait_release": False}

        def show():
            i = state["i"]
            if i >= len(gp.ACTIONS):
                finish()
                return
            key, text, kind = gp.ACTIONS[i]
            step_lbl.config(text=text)
            prog.config(text=f"Passo {i + 1} de {len(gp.ACTIONS)}. Use 'Pular' para manter como está.")

        def advance():
            state["i"] += 1
            state["wait_release"] = True
            self.ui(show)

        def on_input(rel, buttons):
            # roda na thread do controle
            if state["i"] >= len(gp.ACTIONS):
                return
            big = max(rel.items(), key=lambda kv: abs(kv[1]), default=(None, 0.0))
            txt = f"agora: {', '.join(sorted(buttons)) or 'nenhum botão'} · maior eixo: {big[0]} {big[1]:+.2f}"
            self.ui(lambda: live.config(text=txt) if win.winfo_exists() else None)
            if state["wait_release"]:
                if not buttons and abs(big[1]) < 0.3:
                    state["wait_release"] = False
                return
            key, text, kind = gp.ACTIONS[state["i"]]
            if kind == "axis":
                if abs(big[1]) > 0.6:
                    new_map[key] = {"axis": big[0], "invert": big[1] < 0}
                    if key == "zoom":
                        new_map.pop("zoom_trig_in", None)
                        new_map.pop("zoom_trig_out", None)
                    advance()
            else:
                newb = buttons - self._pad_prev_buttons
                if newb:
                    new_map[key] = sorted(newb)[0]
                    advance()

        def skip():
            state["i"] += 1
            show()

        def finish():
            self._pad_wizard = None
            self.pad_map = new_map
            gp.save_mapping(storage.GAMEPAD_FILE, self.pad.kind, new_map)
            self.log("Controle configurado e salvo.")
            if win.winfo_exists():
                win.destroy()

        def defaults():
            self._pad_wizard = None
            self.pad_map = gp.default_mapping(self.pad.kind)
            gp.save_mapping(storage.GAMEPAD_FILE, self.pad.kind, self.pad_map)
            self.log("Controle voltou ao mapeamento padrão.")
            win.destroy()

        def cancel():
            self._pad_wizard = None
            win.destroy()

        ttk.Button(btns, text="Pular", command=skip).pack(side="left")
        ttk.Button(btns, text="Restaurar padrão", command=defaults).pack(side="left", padx=6)
        ttk.Button(btns, text="Cancelar", command=cancel).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", cancel)
        state["wait_release"] = True
        self._pad_wizard = on_input
        show()

    # ================================================================== ajustes de imagem
    def open_image_window(self):
        if not self._need_cam():
            return
        if getattr(self, "img_win", None) is not None and self.img_win.winfo_exists():
            self.img_win.lift()
            return
        from ptz.image import ImageControl, PARAMS, BY_KEY, load_image_presets, save_image_presets
        win = tk.Toplevel(self.root, bg=BG)
        win.title("Ajustes de imagem — NEOiD")
        win.geometry("940x660")
        win.transient(self.root)
        self.img_win = win
        ic = ImageControl(self.cam.visca)
        self.img_ctl = ic
        widgets = {}           # key -> (frame, widget, var, value_label)
        pending = {}           # key -> after id (envio durante arraste)
        presets = load_image_presets(storage.IMAGE_PRESETS_FILE)

        status = ttk.Label(win, text="Lendo os ajustes da câmera…", style="Top.TLabel")
        status.pack(anchor="w", padx=12, pady=(10, 0))
        body = ttk.Frame(win, padding=10)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)
        right = ttk.LabelFrame(body, text="Presets de imagem", padding=10)
        right.pack(side="left", fill="y", padx=(10, 0))

        def fmt(p, v):
            if p.neutral is not None:
                d = int(v) - p.neutral
                return f"{d:+d}"
            return str(int(v))

        def send(key, value):
            def work():
                try:
                    ic.set(key, value)
                except Exception as e:
                    err = str(e)
                    self.ui(lambda: status.config(text=f"A câmera recusou {BY_KEY[key].label}: {err}"))
                    return
                self.ui(refresh_enabled)
            threading.Thread(target=work, daemon=True).start()

        def refresh_enabled():
            for key, (fr, w, var, vl) in widgets.items():
                p = BY_KEY[key]
                if not ic.supported.get(key):
                    continue
                on = ic.enabled(key)
                try:
                    w.state(["!disabled"] if on else ["disabled"])
                except Exception:
                    pass
                if p.kind in ("value", "byte") and vl is not None:
                    vl.config(text=fmt(p, var.get()) if on else fmt(p, var.get()) + "  (automático)"
                              if key in ("shutter", "iris", "gain", "bright", "rgain", "bgain") else fmt(p, var.get()))

        def load_values():
            for key, (fr, w, var, vl) in widgets.items():
                p = BY_KEY[key]
                if not ic.supported.get(key):
                    continue
                val = ic.values.get(key, 0)
                if p.kind == "mode":
                    lab = next((l for v, l in p.options if v == val), f"código {val}")
                    var.set(lab)
                elif p.kind == "onoff":
                    var.set(bool(val))
                else:
                    w.configure(to=p.hi)
                    var.set(val)
                    vl.config(text=fmt(p, val))
            refresh_enabled()

        def build():
            groups = {}
            for p in PARAMS:
                if p.group not in groups:
                    g = ttk.LabelFrame(left, text=p.group, padding=(10, 6))
                    g.pack(fill="x", pady=(0, 8))
                    g.columnconfigure(1, weight=1)
                    groups[p.group] = [g, 0]
                g, row = groups[p.group]
                groups[p.group][1] += 1
                ttk.Label(g, text=p.label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=2)
                vl = None
                if not ic.supported.get(p.key):
                    ttk.Label(g, text="não suportado por esta câmera", style="Muted.TLabel").grid(
                        row=row, column=1, sticky="w")
                    widgets[p.key] = (g, None, None, None)
                    continue
                if p.kind == "mode":
                    var = tk.StringVar()
                    w = ttk.Combobox(g, values=[l for v, l in p.options], textvariable=var, state="readonly", width=28)
                    w.grid(row=row, column=1, sticky="w")
                    w.bind("<<ComboboxSelected>>", lambda e, p=p, var=var: send(
                        p.key, next(v for v, l in p.options if l == var.get())))
                elif p.kind == "onoff":
                    var = tk.BooleanVar()
                    w = ttk.Checkbutton(g, variable=var, command=lambda p=p, var=var: send(p.key, 1 if var.get() else 0))
                    w.grid(row=row, column=1, sticky="w")
                else:
                    var = tk.IntVar()
                    vl = ttk.Label(g, text="", style="Muted.TLabel", width=14)
                    vl.grid(row=row, column=2, sticky="w", padx=(8, 0))

                    def moved(val, p=p, var=var, vl=None):
                        v = int(round(float(val)))
                        var.set(v)
                        widgets[p.key][3].config(text=fmt(p, v))
                        if p.key in pending:
                            win.after_cancel(pending[p.key])
                        pending[p.key] = win.after(150, lambda: send(p.key, var.get()))
                    w = ttk.Scale(g, from_=p.lo, to=p.hi, variable=var, orient="horizontal", command=moved)
                    w.grid(row=row, column=1, sticky="ew")
                widgets[p.key] = (g, w, var, vl)
                if p.key == "wb_mode":
                    groups[p.group][1] += 1
                    ttk.Button(g, text="Ajustar o branco agora (um toque)",
                               command=lambda: threading.Thread(target=ic.wb_one_push, daemon=True).start()
                               ).grid(row=row + 1, column=1, sticky="w", pady=(2, 4))
            bottom = ttk.Frame(left)
            bottom.pack(fill="x")
            ttk.Button(bottom, text="Ler de novo da câmera", command=reload).pack(side="left")
            load_values()
            n_ok = sum(1 for v in ic.supported.values() if v)
            status.config(text=f"{n_ok} de {len(PARAMS)} ajustes disponíveis nesta câmera. "
                               "As mudanças valem na hora, inclusive no vídeo que vai para o OBS.")

        def reload():
            status.config(text="Lendo os ajustes da câmera…")

            def work():
                ic.read_all()
                self.ui(lambda: (load_values(), status.config(text="Ajustes lidos da câmera.")))
            threading.Thread(target=work, daemon=True).start()

        # ---- presets de imagem
        lst = tk.Listbox(right, bg="#1c1e23", fg=FG, selectbackground=ACCENT, relief="flat",
                         font=("Segoe UI", 10), activestyle="none", height=16, width=28)
        lst.pack(fill="y", expand=True)

        def refresh_presets():
            lst.delete(0, "end")
            for pr in presets:
                lst.insert("end", pr["name"])

        def selected():
            sel = lst.curselection()
            if not sel:
                messagebox.showinfo("Ajustes de imagem", "Selecione um preset na lista.", parent=win)
                return None
            return presets[sel[0]]

        def save_new():
            name = simpledialog.askstring("Novo preset de imagem",
                                          "Nome (ex.: Culto noite, Batismo, Luz do dia):", parent=win)
            if not name:
                return
            for pr in presets:
                if pr["name"] == name:
                    if not messagebox.askyesno("Ajustes de imagem", f"Substituir o preset '{name}'?", parent=win):
                        return
                    pr["values"] = ic.snapshot()
                    break
            else:
                presets.append({"name": name, "values": ic.snapshot()})
            save_image_presets(storage.IMAGE_PRESETS_FILE, presets)
            refresh_presets()
            self.log(f"Preset de imagem '{name}' salvo.")

        def apply_sel():
            pr = selected()
            if not pr:
                return
            status.config(text=f"Aplicando '{pr['name']}'…")

            def work():
                done, failed = ic.apply(pr["values"])
                ic.read_all()

                def fin():
                    load_values()
                    msg = f"Preset '{pr['name']}' aplicado."
                    if failed:
                        msg += " A câmera recusou: " + ", ".join(BY_KEY[k].label for k in failed) + "."
                    status.config(text=msg)
                    self.log(msg)
                self.ui(fin)
            threading.Thread(target=work, daemon=True).start()

        def delete_sel():
            pr = selected()
            if pr and messagebox.askyesno("Ajustes de imagem", f"Excluir o preset '{pr['name']}'?", parent=win):
                presets.remove(pr)
                save_image_presets(storage.IMAGE_PRESETS_FILE, presets)
                refresh_presets()

        lst.bind("<Double-Button-1>", lambda e: apply_sel())
        ttk.Button(right, text="▶ Aplicar", style="Accent.TButton", command=apply_sel).pack(fill="x", pady=(8, 2))
        ttk.Button(right, text="Salvar ajustes atuais…", command=save_new).pack(fill="x", pady=2)
        ttk.Button(right, text="Excluir", command=delete_sel).pack(fill="x", pady=2)
        ttk.Label(right, text="Um preset guarda exposição, balanço\nde branco e imagem, para trocar de\n"
                              "cenário de luz com um clique.", style="Muted.TLabel", justify="left").pack(
            anchor="w", pady=(10, 0))
        refresh_presets()

        def first_read():
            try:
                ic.read_all()
            except Exception as e:
                err = str(e)
                self.ui(lambda: status.config(text=f"Erro ao ler a câmera: {err}"))
                return
            self.ui(build)
        threading.Thread(target=first_read, daemon=True).start()

    # ================================================================== calibração
    def calibrate(self):
        if not self._need_cam():
            return
        if not messagebox.askyesno(
                "Calibrar velocidades",
                "A câmera vai girar para os lados, para cima e dar zoom por cerca de 1 a 2 minutos, "
                "para medir as velocidades reais.\n\nEvite fazer isso com a câmera no ar.\n\nContinuar?"):
            return
        self.pause_tracking("calibração")
        self.calib_stop = threading.Event()
        self.btn_calib.config(state="disabled")

        def prog(frac, msg):
            self.ui(lambda: (self.progress.config(value=frac), self.lbl_calib.config(text=msg)))

        def work():
            try:
                cal = run_calibration(self.cam, prog, self.calib_stop)
            except Exception as e:
                cal = None
                self.ui(lambda: self.log(f"Erro na calibração: {e}"))

            def done():
                self.btn_calib.config(state="normal")
                self.calib_stop = None
                self.progress.config(value=0)
                if cal:
                    self.cal = cal
                    cal.save(storage.CALIB_FILE)
                    if self.player:
                        self.player.cal = cal
                    self.lbl_calib.config(text="Calibrado ✓")
                    pan = cal.pan.full()
                    self.log("Calibração salva. Pan: nível 1 = %.1f u/s, nível máx = %.0f u/s; "
                             "zoom: nível 0 = %.0f u/s." % (pan[0][1], pan[-1][1], cal.zoom.speed(0)))
                else:
                    self.lbl_calib.config(text="Calibração cancelada")
            self.ui(done)

        threading.Thread(target=work, daemon=True).start()

    # ================================================================== gravação
    def toggle_record(self):
        if not self._need_cam():
            return
        if not self.recorder.recording:
            if self.player:
                self.player.stop()
            self.recorder.start()
            self.btn_rec.config(text="■  Parar gravação")
            self.log("Gravando… faça o movimento e clique em 'Parar gravação'.")
            return
        traj = self.recorder.stop(smoothing=float(self.var_smooth.get()))
        self.btn_rec.config(text="●  Gravar movimento")
        if traj.duration < 0.3:
            self.log("Nenhum movimento detectado na gravação.")
            return
        name = simpledialog.askstring("Novo preset", f"Movimento de {traj.duration:.1f}s gravado.\nNome do preset:",
                                      parent=self.root)
        if not name:
            self.log("Gravação descartada.")
            return
        self.presets.append(MotionPreset(name, "gravado", trajectory=traj))
        self._persist()
        self.log(f"Preset '{name}' salvo ({traj.duration:.1f}s).")

    # ================================================================== presets
    def _refresh_presets(self):
        self.lst_presets.delete(0, "end")
        for p in self.presets:
            dur = p.build().duration
            kind = "gravado" if p.kind == "gravado" else f"{len(p.keyframes)} keyframes"
            hk = f"[{p.hotkey}] " if p.hotkey else ""
            self.lst_presets.insert("end", f"{hk}{p.name}   —  {dur:.1f}s · {kind}")

    def _persist(self):
        storage.save_presets(self.presets)
        self._refresh_presets()

    def _selected_preset(self):
        sel = self.lst_presets.curselection()
        if not sel:
            messagebox.showinfo("PTZ Studio", "Selecione um preset na lista.")
            return None
        return self.presets[sel[0]]

    def play_preset(self, p):
        if not self._need_cam():
            return
        if self.recorder and self.recorder.recording:
            self.log("Pare a gravação antes de reproduzir.")
            return
        self.pause_tracking("preset de movimento")
        speed = float(self.var_pspeed.get()) * p.speed
        traj = p.build()
        self.log(f"Reproduzindo '{p.name}' ({traj.duration / speed:.1f}s)…")
        pk = traj.peak_velocity()
        lim = (self.cal.pan.max_speed(), self.cal.tilt.max_speed(), self.cal.zoom.max_speed())
        fast = [n for n, v, m in zip(("pan", "tilt", "zoom"), pk, lim) if v * speed > m * 0.95]
        if fast:
            self.log("Aviso: este movimento pede mais velocidade de " + ", ".join(fast) +
                     " do que a câmera alcança — aumente a duração ou reduza a velocidade de reprodução.")

        def prog(f):
            self.ui(lambda: self.progress.config(value=f))

        def done(rep):
            def show():
                if rep.get("erro"):
                    self.log(f"Erro: {rep['erro']}")
                elif rep.get("interrompido"):
                    self.log("Reprodução interrompida.")
                elif "erro_medio_pan" in rep:
                    self.log("Concluído. Desvio médio: pan %.1f · tilt %.1f · zoom %.0f (unidades da câmera)"
                             % (rep["erro_medio_pan"], rep["erro_medio_tilt"], rep["erro_medio_zoom"]))
                self.progress.config(value=0)
            self.ui(show)

        self.player.play_async(traj, speed, prog, done)

    def play_selected(self):
        p = self._selected_preset()
        if p:
            self.play_preset(p)

    def play_hotkey(self, key):
        for p in self.presets:
            if p.hotkey == key:
                self.play_preset(p)
                return

    def goto_preset_start(self):
        p = self._selected_preset()
        if p and self._need_cam():
            pa, ti, zo = p.build().start()
            self._cam_call(lambda c: c.goto(round(pa), round(ti), round(zo)))

    def rename_preset(self):
        p = self._selected_preset()
        if not p:
            return
        name = simpledialog.askstring("Renomear", "Novo nome:", initialvalue=p.name, parent=self.root)
        if name:
            p.name = name
            self._persist()

    def set_hotkey(self):
        p = self._selected_preset()
        if not p:
            return
        win = tk.Toplevel(self.root, bg=PANEL, padx=14, pady=14)
        win.title("Atalho")
        win.transient(self.root)
        ttk.Label(win, text=f"Tecla de atalho para '{p.name}':").pack(anchor="w")
        var = tk.StringVar(value=p.hotkey)
        ttk.Combobox(win, values=HOTKEYS, textvariable=var, state="readonly", width=8).pack(pady=8, anchor="w")

        def ok():
            k = var.get()
            for o in self.presets:
                if o is not p and k and o.hotkey == k:
                    o.hotkey = ""
            p.hotkey = k
            self._persist()
            win.destroy()
        ttk.Button(win, text="OK", style="Accent.TButton", command=ok).pack(anchor="e")

    def delete_preset(self):
        p = self._selected_preset()
        if p and messagebox.askyesno("Excluir", f"Excluir o preset '{p.name}'?"):
            self.presets.remove(p)
            self._persist()

    def edit_keyframe_preset(self):
        p = self._selected_preset()
        if not p:
            return
        if p.kind != "keyframes":
            messagebox.showinfo("PTZ Studio", "Só presets montados por keyframes podem ser editados aqui.")
            return
        self.keyframes = [Keyframe(**vars(k)) for k in p.keyframes]
        self._editing = p
        self._refresh_kf()
        self.log(f"Keyframes de '{p.name}' carregados no editor. Salve com o mesmo nome para substituir.")

    # ================================================================== keyframes
    def _refresh_kf(self):
        self.lst_kf.delete(0, "end")
        for i, k in enumerate(self.keyframes):
            if i == 0:
                info = "início"
            else:
                info = f"{k.duration:.1f}s {k.easing}"
            if k.hold:
                info += f" +pausa {k.hold:.1f}s"
            self.lst_kf.insert("end", f"{i + 1:2d}. P{k.pan:6.0f} T{k.tilt:6.0f} Z{k.zoom:6.0f}  {info}")
        if len(self.keyframes) >= 2:
            d = keyframes_to_trajectory(self.keyframes).duration
            self.lbl_kf_total.config(text=f"Duração total: {d:.1f}s")
        else:
            self.lbl_kf_total.config(text="Adicione pelo menos 2 pontos.")

    def add_keyframe(self):
        if not self._need_cam():
            return
        st = self.cam.get_state()
        k = Keyframe(st.pan, st.tilt, st.zoom, float(self.var_kdur.get()), self.var_kease.get(),
                     float(self.var_khold.get()))
        sel = self.lst_kf.curselection()
        if sel:
            self.keyframes.insert(sel[0] + 1, k)
        else:
            self.keyframes.append(k)
        self._refresh_kf()

    def update_keyframe(self):
        sel = self.lst_kf.curselection()
        if not sel:
            return
        k = self.keyframes[sel[0]]
        k.duration = float(self.var_kdur.get())
        k.easing = self.var_kease.get()
        k.hold = float(self.var_khold.get())
        self._refresh_kf()
        self.lst_kf.selection_set(sel[0])

    def goto_keyframe(self):
        sel = self.lst_kf.curselection()
        if sel and self._need_cam():
            k = self.keyframes[sel[0]]
            self._cam_call(lambda c: c.goto(round(k.pan), round(k.tilt), round(k.zoom)))

    def move_keyframe(self, d):
        sel = self.lst_kf.curselection()
        if not sel:
            return
        i, j = sel[0], sel[0] + d
        if 0 <= j < len(self.keyframes):
            self.keyframes[i], self.keyframes[j] = self.keyframes[j], self.keyframes[i]
            self._refresh_kf()
            self.lst_kf.selection_set(j)

    def remove_keyframe(self):
        sel = self.lst_kf.curselection()
        if sel:
            del self.keyframes[sel[0]]
            self._refresh_kf()

    def clear_keyframes(self):
        self.keyframes = []
        self._editing = None
        self._refresh_kf()

    def test_keyframes(self):
        if len(self.keyframes) < 2:
            self.log("Adicione pelo menos 2 keyframes.")
            return
        self.play_preset(MotionPreset("teste", "keyframes", keyframes=list(self.keyframes)))

    def save_keyframes(self):
        if len(self.keyframes) < 2:
            self.log("Adicione pelo menos 2 keyframes.")
            return
        editing = getattr(self, "_editing", None)
        name = simpledialog.askstring("Salvar preset", "Nome do preset:",
                                      initialvalue=editing.name if editing else "", parent=self.root)
        if not name:
            return
        kfs = [Keyframe(**vars(k)) for k in self.keyframes]
        if editing and editing.name == name and editing in self.presets:
            editing.keyframes = kfs
        else:
            self.presets.append(MotionPreset(name, "keyframes", keyframes=kfs))
        self._persist()
        self.log(f"Preset '{name}' salvo.")

    # ================================================================== saída
    def _on_close(self):
        self.cfg.update(jog_speed=int(self.var_jog.get()), zoom_speed=int(self.var_zspeed.get()))
        self._apply_track_settings()
        storage.save_config(self.cfg)
        if self.player:
            self.player.stop()
        if self.tracker:
            self.tracker.stop()
        if self.video:
            self.video.stop()
        if getattr(self, "track_video", None):
            self.track_video.stop()
        if self.cam:
            self.cam.close()
        if self.sim:
            self.sim.stop()
        self.root.destroy()
        # a biblioteca NDI mantém threads próprias vivas: sem isto o processo continuaria
        # aberto (invisível), recebendo vídeo e pesando no PC
        from ptz.ndi import hard_exit
        hard_exit(0)


_INSTANCE_LOCK = None


def _single_instance():
    """True se este é o único PTZ Studio aberto. Duas cópias brigam pela porta VISCA."""
    global _INSTANCE_LOCK
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", 52399))
        s.listen(1)
    except OSError:
        s.close()
        return False
    _INSTANCE_LOCK = s
    return True


def _setup_crash_log():
    """Grava erros em dados/erros.log. Na versão instalada não há janela de console, então
    sem isto um erro fatal fecha o programa sem deixar pista nenhuma."""
    import faulthandler
    import sys
    import traceback
    path = os.path.join(storage.BASE, "erros.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
            os.replace(path, path + ".antigo")
        f = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} · PTZ Studio {__version__} iniciado =====\n")
    faulthandler.enable(f, all_threads=True)          # erros "duros" (dentro de DLLs como a do NDI)

    def hook(tp, val, tb):
        f.write(time.strftime("%H:%M:%S ") + "".join(traceback.format_exception(tp, val, tb)))
    sys.excepthook = hook
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)
    tk.Tk.report_callback_exception = lambda self, tp, val, tb: hook(tp, val, tb)


def main():
    _setup_crash_log()
    if not _single_instance():
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo("PTZ Studio", "O PTZ Studio já está aberto.\n\n"
                            "Procure a janela na barra de tarefas. Duas cópias abertas brigam "
                            "pela conexão com a câmera.")
        r.destroy()
        return
    root = tk.Tk()
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
