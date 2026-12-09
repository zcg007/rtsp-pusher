# -*- coding: utf-8 -*-
"""
RTSP Pusher 图形界面
====================
深色主题，纯标准库 tkinter，单文件即可运行。
所有跨线程 UI 更新统一走 self.after(...)。
"""
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

import core

# --------------------------------------------------------------------------
# 配色
# --------------------------------------------------------------------------
C_BG = "#1b1e24"
C_PANEL = "#232730"
C_PANEL2 = "#2b303b"
C_BORDER = "#343a46"
C_TEXT = "#d8dee9"
C_DIM = "#8b95a7"
C_ACCENT = "#4c9aff"
C_GREEN = "#3fb950"
C_RED = "#f85149"
C_YELLOW = "#d29922"
C_LOG_BG = "#15181d"

FONT_UI = ("Microsoft YaHei UI", 10)
FONT_UI_S = ("Microsoft YaHei UI", 9)
FONT_BOLD = ("Microsoft YaHei UI", 10, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 13, "bold")
FONT_MONO = ("Consolas", 9)


def _dark_style(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=C_BG, foreground=C_TEXT, font=FONT_UI,
                    fieldbackground=C_PANEL2, bordercolor=C_BORDER,
                    lightcolor=C_BORDER, darkcolor=C_BORDER)
    style.configure("TFrame", background=C_BG)
    style.configure("Panel.TFrame", background=C_PANEL)
    style.configure("TLabel", background=C_BG, foreground=C_TEXT)
    style.configure("Panel.TLabel", background=C_PANEL, foreground=C_TEXT)
    style.configure("Dim.TLabel", background=C_PANEL, foreground=C_DIM, font=FONT_UI_S)
    style.configure("Head.TLabel", background=C_PANEL, foreground=C_ACCENT, font=FONT_BOLD)
    style.configure("TButton", background=C_PANEL2, foreground=C_TEXT, borderwidth=1,
                    focusthickness=0, padding=(12, 6))
    style.map("TButton",
              background=[("active", "#3a4150"), ("disabled", "#262a33")],
              foreground=[("disabled", "#5a6272")])
    style.configure("Accent.TButton", background=C_ACCENT, foreground="#ffffff",
                    font=FONT_BOLD, padding=(16, 8))
    style.map("Accent.TButton",
              background=[("active", "#3d84e0"), ("disabled", "#2c3a4f")],
              foreground=[("disabled", "#6b7688")])
    style.configure("Danger.TButton", background="#8a2b28", foreground="#ffd7d5",
                    font=FONT_BOLD, padding=(16, 8))
    style.map("Danger.TButton", background=[("active", "#a83a36"), ("disabled", "#3a2422")],
              foreground=[("disabled", "#7a6563")])
    style.configure("TCheckbutton", background=C_PANEL, foreground=C_TEXT)
    style.map("TCheckbutton", background=[("active", C_PANEL)])
    style.configure("TRadiobutton", background=C_PANEL, foreground=C_TEXT)
    style.map("TRadiobutton", background=[("active", C_PANEL)])
    style.configure("TEntry", fieldbackground=C_PANEL2, foreground=C_TEXT,
                    insertcolor=C_TEXT, bordercolor=C_BORDER, padding=5)
    style.configure("TCombobox", fieldbackground=C_PANEL2, background=C_PANEL2,
                    foreground=C_TEXT, arrowcolor=C_TEXT, padding=4)
    style.map("TCombobox", fieldbackground=[("readonly", C_PANEL2)])
    style.configure("TSpinbox", fieldbackground=C_PANEL2, foreground=C_TEXT,
                    arrowcolor=C_TEXT, padding=4)
    style.configure("Vertical.TScrollbar", background=C_PANEL2, troughcolor=C_BG,
                    bordercolor=C_BG, arrowcolor=C_DIM)
    style.configure("TProgressbar", background=C_ACCENT, troughcolor=C_PANEL2,
                    bordercolor=C_PANEL2)
    style.configure("Push.Horizontal.TProgressbar", background=C_ACCENT,
                    troughcolor=C_PANEL2, bordercolor=C_PANEL2, thickness=8)
    style.configure("Card.TLabelframe", background=C_PANEL, bordercolor=C_BORDER)
    style.configure("Card.TLabelframe.Label", background=C_PANEL, foreground=C_ACCENT,
                    font=FONT_BOLD)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = core.load_settings()
        self.bins = core.binaries()
        self.media = None
        self.file_path = ""
        self.url_var = None
        self._pushing = False
        self._server_on = False
        self._probe_seq = 0
        self._prog = {}
        self._last_verify = ""
        self._q = queue.Queue()

        self.server = core.MediaMTXServer(
            self.bins.get("mediamtx") or "",
            on_log=lambda s: self._ui(self._append_log, s),
            on_state=lambda ok, msg: self._ui(self._set_server_state, ok, msg),
        )
        self.pusher = core.Pusher(
            on_log=lambda s: self._ui(self._append_log, s),
            on_progress=lambda d: self._ui(self._on_progress, d),
            on_exit=lambda code: self._ui(self._on_push_exit, code),
        )

        self._build()
        self._fit_window()
        self._check_env()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(40, self._drain)

    # ------------------------------------------------------------------
    # UI 骨架
    # ------------------------------------------------------------------
    def _fit_window(self):
        """
        按控件真实需求定窗口大小。

        原来是写死 geometry("1180x780")。125% 缩放（DPI 120）下控件实际需要
        1193x805，窗口比内容小，右边一列按钮和底部日志直接被裁掉，
        用户还得手动拉窗口。这里改成取「需求尺寸」和「屏幕可用区域」的较小值，
        minsize 也一起按需求给，保证内容永远放得下。
        """
        r = self.root
        r.update_idletasks()
        need_w = max(r.winfo_reqwidth(), 1180)
        need_h = max(r.winfo_reqheight(), 780)

        # 留出任务栏和窗口边框，别让窗口贴满整个屏幕
        sw = r.winfo_screenwidth()
        sh = r.winfo_screenheight()
        max_w = int(sw * 0.92)
        max_h = int(sh * 0.88)

        w = min(need_w, max_w)
        h = min(need_h, max_h)
        # 居中
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        r.geometry(f"{w}x{h}+{x}+{y}")
        # 最小尺寸取需求值和上限的较小值，避免在小屏上被卡死拉不动
        r.minsize(min(need_w, max_w), min(need_h, max_h))

    def _build(self):
        r = self.root
        r.title(f"{core.APP_NAME} v{core.APP_VERSION}  —  纯 copy 推流 / 带 SPS·PPS 的 IDR")
        r.configure(bg=C_BG)
        _set_window_icon(r)
        _dark_style(r)
        # 尺寸在控件建完之后按实际需求算（见 _fit_window），
        # 硬编码 1180x780 在 125% 缩放下会小于控件需求，右侧和底部被裁掉。

        # 顶部标题条
        top = tk.Frame(r, bg=C_PANEL, height=52)
        top.pack(fill="x", side="top")
        top.pack_propagate(False)
        tk.Label(top, text="▶  RTSP 推流器", bg=C_PANEL, fg=C_ACCENT,
                 font=FONT_TITLE).pack(side="left", padx=16)
        tk.Label(top, text="视频流零转码 · Annex-B 带内参数集 · 每个 IDR 自带 SPS/PPS",
                 bg=C_PANEL, fg=C_DIM, font=FONT_UI_S).pack(side="left", padx=4)
        self.lbl_env = tk.Label(top, text="", bg=C_PANEL, fg=C_DIM, font=FONT_UI_S)
        self.lbl_env.pack(side="right", padx=16)

        body = tk.Frame(r, bg=C_BG)
        body.pack(fill="both", expand=True, padx=10, pady=10)

        left = tk.Frame(body, bg=C_BG, width=470)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(body, bg=C_BG)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))

        self._build_file(left)
        self._build_info(left)
        self._build_options(left)
        self._build_server(right)
        self._build_push(right)
        self._build_log(right)

        # 建完控件后刷新一次地址
        self._refresh_url()

    # -- 文件区 --------------------------------------------------------
    def _build_file(self, parent):
        box = ttk.LabelFrame(parent, text=" 1. 选择视频文件 ", style="Card.TLabelframe",
                             padding=10)
        box.pack(fill="x")

        row = tk.Frame(box, bg=C_PANEL)
        row.pack(fill="x")
        self.ent_path = ttk.Entry(row, textvariable=tk.StringVar(value=self.cfg["last_dir"]),
                                  font=FONT_UI_S)
        self.ent_path.pack(side="left", fill="x", expand=True, ipady=2)
        ttk.Button(row, text="浏览…", command=self.on_browse, width=8).pack(side="left", padx=(6, 0))

        self.lbl_file = tk.Label(box, text="尚未选择文件", bg=C_PANEL, fg=C_DIM,
                                 font=FONT_UI_S, anchor="w", justify="left",
                                 wraplength=420)
        self.lbl_file.pack(fill="x", pady=(8, 0))

    # -- 媒体信息 ------------------------------------------------------
    def _build_info(self, parent):
        box = ttk.LabelFrame(parent, text=" 2. 媒体信息 ", style="Card.TLabelframe",
                             padding=10)
        box.pack(fill="x", pady=(10, 0))

        grid = tk.Frame(box, bg=C_PANEL)
        grid.pack(fill="x")
        self.info_vars = {}
        rows = [
            ("codec", "视频编码"), ("res", "分辨率"), ("fps", "帧率"),
            ("bitrate", "码率"), ("duration", "时长"), ("audio", "音频"),
            ("gop", "关键帧"), ("bsf", "参数集"),
        ]
        for i, (key, label) in enumerate(rows):
            r, c = divmod(i, 2)
            tk.Label(grid, text=label, bg=C_PANEL, fg=C_DIM, font=FONT_UI_S,
                     anchor="w", width=8).grid(row=r, column=c * 2, sticky="w", pady=2)
            var = tk.StringVar(value="—")
            tk.Label(grid, textvariable=var, bg=C_PANEL, fg=C_TEXT, font=FONT_UI_S,
                     anchor="w").grid(row=r, column=c * 2 + 1, sticky="w", padx=(0, 14), pady=2)
            self.info_vars[key] = var

        self.lbl_hint = tk.Label(box, text="", bg=C_PANEL, fg=C_YELLOW, font=FONT_UI_S,
                                 anchor="w", justify="left", wraplength=420)
        self.lbl_hint.pack(fill="x", pady=(8, 0))

    # -- 推流设置 ------------------------------------------------------
    def _build_options(self, parent):
        box = ttk.LabelFrame(parent, text=" 3. 推流设置 ", style="Card.TLabelframe",
                             padding=10)
        box.pack(fill="x", pady=(10, 0))

        self.var_loop = tk.BooleanVar(value=bool(self.cfg["loop"]))
        self.var_start = tk.StringVar(value=str(self.cfg.get("start") or ""))
        self.var_audio = tk.StringVar(value=self.cfg.get("audio_mode") or "auto")

        r1 = tk.Frame(box, bg=C_PANEL)
        r1.pack(fill="x")
        ttk.Checkbutton(r1, text="循环推流（播完自动重播）",
                        variable=self.var_loop).pack(side="left")
        tk.Label(r1, text="  起始时间", bg=C_PANEL, fg=C_DIM,
                 font=FONT_UI_S).pack(side="left")
        e = ttk.Entry(r1, textvariable=self.var_start, width=13, font=FONT_UI_S)
        e.pack(side="left", padx=4)
        tk.Label(r1, text="如 00:01:30（留空从头）", bg=C_PANEL, fg=C_DIM,
                 font=FONT_UI_S).pack(side="left")

        r2 = tk.Frame(box, bg=C_PANEL)
        r2.pack(fill="x", pady=(8, 0))
        tk.Label(r2, text="音频：", bg=C_PANEL, fg=C_DIM, font=FONT_UI_S).pack(side="left")
        for val, text in (("auto", "自动"), ("copy", "复制"),
                          ("aac", "转 AAC"), ("drop", "丢弃")):
            ttk.Radiobutton(r2, text=text, value=val, variable=self.var_audio,
                            command=self._refresh_hint).pack(side="left", padx=(2, 8))

        self.lbl_plan = tk.Label(box, text="", bg=C_PANEL, fg=C_DIM, font=FONT_UI_S,
                                 anchor="w", justify="left", wraplength=420)
        self.lbl_plan.pack(fill="x", pady=(8, 0))

    # -- 服务器 --------------------------------------------------------
    def _build_server(self, parent):
        box = ttk.LabelFrame(parent, text=" 4. RTSP 服务器（内置 MediaMTX） ",
                             style="Card.TLabelframe", padding=10)
        box.pack(fill="x")

        row = tk.Frame(box, bg=C_PANEL)
        row.pack(fill="x")
        tk.Label(row, text="端口", bg=C_PANEL, fg=C_DIM,
                 font=FONT_UI_S).pack(side="left")
        self.var_port = tk.StringVar(value=str(self.cfg.get("port") or 8554))
        self.spn_port = ttk.Spinbox(row, from_=1024, to=65535, width=7,
                                    textvariable=self.var_port, font=FONT_UI_S)
        self.spn_port.pack(side="left", padx=4)
        tk.Label(row, text="流名称", bg=C_PANEL, fg=C_DIM,
                 font=FONT_UI_S).pack(side="left", padx=(12, 0))
        self.var_pathname = tk.StringVar(value=self.cfg.get("path_name") or "mystream")
        ent_pn = ttk.Entry(row, textvariable=self.var_pathname, width=14, font=FONT_UI_S)
        ent_pn.pack(side="left", padx=4)
        tk.Label(row, text="→ rtsp://IP:端口/流名称", bg=C_PANEL, fg=C_DIM,
                 font=FONT_UI_S).pack(side="left")
        self.lbl_pn_hint = tk.Label(box, text="", bg=C_PANEL, fg=C_DIM,
                                    font=FONT_UI_S, anchor="w", justify="left",
                                    wraplength=460)
        self.lbl_pn_hint.pack(fill="x", pady=(4, 0))
        self.var_pathname.trace_add("write", lambda *a: self._refresh_url())
        self.var_port.trace_add("write", lambda *a: self._refresh_url())

        row2 = tk.Frame(box, bg=C_PANEL)
        row2.pack(fill="x", pady=(10, 0))
        self.btn_server = ttk.Button(row2, text="启动服务器", command=self.on_toggle_server)
        self.btn_server.pack(side="left")
        self.lbl_server = tk.Label(row2, text="● 未启动", bg=C_PANEL, fg=C_DIM,
                                   font=FONT_BOLD)
        self.lbl_server.pack(side="left", padx=12)
        self.lbl_readers = tk.Label(row2, text="", bg=C_PANEL, fg=C_DIM, font=FONT_UI_S)
        self.lbl_readers.pack(side="left")

    # -- 推流控制 ------------------------------------------------------
    def _build_push(self, parent):
        box = ttk.LabelFrame(parent, text=" 5. 推流 ", style="Card.TLabelframe", padding=10)
        box.pack(fill="x", pady=(10, 0))

        row = tk.Frame(box, bg=C_PANEL)
        row.pack(fill="x")
        tk.Label(row, text="推流地址", bg=C_PANEL, fg=C_DIM,
                 font=FONT_UI_S).pack(side="left")
        self.ent_url = ttk.Entry(row, font=FONT_MONO)
        self.ent_url.pack(side="left", fill="x", expand=True, padx=6, ipady=2)
        ttk.Button(row, text="复制", width=6, command=self.on_copy_url).pack(side="left")

        # 给别人用的地址：很多用户卡在「界面给的地址别的电脑连不上」
        self.lbl_share = tk.Label(box, text="", bg=C_PANEL, fg=C_ACCENT,
                                  font=FONT_UI_S, anchor="w", justify="left",
                                  wraplength=560)
        self.lbl_share.pack(fill="x", pady=(6, 0))

        row2 = tk.Frame(box, bg=C_PANEL)
        row2.pack(fill="x", pady=(10, 0))
        self.btn_push = ttk.Button(row2, text="● 开始推流", style="Accent.TButton",
                                   command=self.on_toggle_push, width=14)
        self.btn_push.pack(side="left")
        self.btn_verify = ttk.Button(row2, text="验证 SPS/PPS", command=self.on_verify,
                                     width=13)
        self.btn_verify.pack(side="left", padx=6)
        self.btn_play = ttk.Button(row2, text="本地预览", command=self.on_play, width=11)
        self.btn_play.pack(side="left")
        self.btn_copy_cmd = ttk.Button(row2, text="复制命令行", command=self.on_copy_cmd,
                                       width=12)
        self.btn_copy_cmd.pack(side="left", padx=6)

        self.lbl_status = tk.Label(box, text="就绪", bg=C_PANEL, fg=C_DIM,
                                   font=FONT_UI_S, anchor="w")
        self.lbl_status.pack(fill="x", pady=(8, 4))
        self.pbar = ttk.Progressbar(box, mode="determinate", maximum=1000,
                                    style="Push.Horizontal.TProgressbar")
        self.pbar.pack(fill="x")
        self.lbl_stat2 = tk.Label(box, text="", bg=C_PANEL, fg=C_DIM,
                                  font=FONT_MONO, anchor="w")
        self.lbl_stat2.pack(fill="x", pady=(4, 0))

    # -- 日志 ----------------------------------------------------------
    def _build_log(self, parent):
        box = ttk.LabelFrame(parent, text=" 日志 ", style="Card.TLabelframe", padding=8)
        box.pack(fill="both", expand=True, pady=(10, 0))

        wrap = tk.Frame(box, bg=C_PANEL)
        wrap.pack(fill="both", expand=True)
        self.txt_log = tk.Text(wrap, bg=C_LOG_BG, fg=C_TEXT, font=FONT_MONO,
                               insertbackground=C_TEXT, relief="flat", wrap="word",
                               padx=8, pady=6, height=10)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb.set)
        self.txt_log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.txt_log.tag_configure("err", foreground=C_RED)
        self.txt_log.tag_configure("ok", foreground=C_GREEN)
        self.txt_log.tag_configure("warn", foreground=C_YELLOW)
        self.txt_log.tag_configure("dim", foreground=C_DIM)

        bar = tk.Frame(box, bg=C_PANEL)
        bar.pack(fill="x", pady=(6, 0))
        ttk.Button(bar, text="清空日志", command=self._clear_log, width=10).pack(side="right")

    # ------------------------------------------------------------------
    # 线程安全调度
    # ------------------------------------------------------------------
    # Tkinter 不是线程安全的，工作线程里直接调 root.after() 会偶发
    # Tcl_AsyncDelete 崩溃。这里统一走队列：工作线程只入队，主线程
    # 用 after() 定时排空。
    def _ui(self, fn, *args):
        self._q.put((fn, args))

    def _drain(self):
        try:
            while True:
                fn, args = self._q.get_nowait()
                try:
                    fn(*args)
                except Exception as e:          # 单个回调出错不拖垮整个 UI
                    self._append_log(f"界面回调出错：{e}", "err")
        except queue.Empty:
            pass
        self.root.after(40, self._drain)

    def _append_log(self, text: str, tag: str = ""):
        if not text:
            return
        ts = time.strftime("%H:%M:%S")
        low = text.lower()
        if not tag:
            if "error" in low or "invalid" in low or "failed" in low or "错误" in text:
                tag = "err"
            elif "warn" in low or "deprecated" in low:
                tag = "warn"
        self.txt_log.insert("end", f"[{ts}] {text}\n", tag)
        # 限制行数
        lines = int(self.txt_log.index("end-1c").split(".")[0])
        if lines > 1200:
            self.txt_log.delete("1.0", f"{lines - 1000}.0")
        self.txt_log.see("end")

    def _clear_log(self):
        self.txt_log.delete("1.0", "end")

    # ------------------------------------------------------------------
    # 环境检查
    # ------------------------------------------------------------------
    def _check_env(self):
        # 先清掉上次异常退出留下的临时目录（强杀时 stop() 来不及删）
        try:
            n = core.cleanup_stale_tmp()
            if n:
                self._append_log(f"清理了 {n} 个上次残留的临时目录", "dim")
        except Exception:
            pass
        missing = [k for k, v in self.bins.items() if not v]
        if missing:
            self.lbl_env.config(text="缺少: " + ", ".join(missing), fg=C_RED)
            self._append_log(f"缺少组件: {', '.join(missing)}", "err")
            self._append_log("请把 ffmpeg.exe / ffprobe.exe 放进 ffmpeg 目录，"
                             "mediamtx.exe 放进 mediamtx 目录。", "dim")
        else:
            self.lbl_env.config(text="ffmpeg / ffprobe / mediamtx 就绪", fg=C_GREEN)
            self._append_log("环境就绪", "ok")
            self._append_log(f"ffmpeg  : {self.bins['ffmpeg']}", "dim")
            self._append_log(f"mediamtx: {self.bins['mediamtx']}", "dim")

    # ------------------------------------------------------------------
    # 文件选择 & 探测
    # ------------------------------------------------------------------
    def on_browse(self):
        init = self.cfg.get("last_dir") or ""
        if not os.path.isdir(init):
            init = os.path.expanduser("~")
        path = filedialog.askopenfilename(
            title="选择要推流的视频文件",
            initialdir=init,
            filetypes=[
                ("视频文件", "*.mp4 *.mkv *.ts *.mov *.flv *.avi *.m4v *.h264 *.h265 *.hevc *.m2ts *.webm *.wmv *.mpg *.mpeg"),
                ("所有文件", "*.*"),
            ])
        if path:
            self.load_file(path)

    def load_file(self, path: str):
        self.file_path = path
        self.ent_path.delete(0, "end")
        self.ent_path.insert(0, path)
        self.cfg["last_dir"] = os.path.dirname(path)
        name = os.path.basename(path)
        self.lbl_file.config(text=name, fg=C_TEXT)
        self.root.title(f"{core.APP_NAME} — {name}")
        for v in self.info_vars.values():
            v.set("…")
        self._probe_seq += 1
        seq = self._probe_seq
        threading.Thread(target=self._probe_worker, args=(seq, path), daemon=True).start()

    def _probe_worker(self, seq, path):
        media = core.probe_media(self.bins.get("ffprobe") or "", path)
        kf_count, gop_max = (0, 0.0)
        if media.get("ok") and media.get("video"):
            kf_count, gop_max = core.probe_keyframes(
                self.bins.get("ffprobe") or "", path, limit=60.0)
        self._ui(self._apply_probe, seq, media, kf_count, gop_max)

    def _apply_probe(self, seq, media, kf_count, gop_max):
        if seq != self._probe_seq:
            return
        if not media.get("ok"):
            for v in self.info_vars.values():
                v.set("—")
            self.lbl_hint.config(text=f"探测失败：{media.get('error', '')}", fg=C_RED)
            self._append_log(f"探测失败：{media.get('error', '')}", "err")
            self.media = None
            return

        self.media = media
        v = media.get("video") or {}
        a = media.get("audio") or {}

        self.info_vars["codec"].set((v.get("codec") or "?").upper() +
                                    (f" / {v['profile']}" if v.get("profile") else ""))
        self.info_vars["res"].set(f"{v.get('width', 0)}×{v.get('height', 0)}")
        self.info_vars["fps"].set(f"{v.get('fps', 0):.2f} fps" if v.get("fps") else "—")
        vbr = v.get("bit_rate") or media.get("bit_rate")
        self.info_vars["bitrate"].set(core.fmt_bitrate(vbr))
        self.info_vars["duration"].set(core.fmt_duration(media.get("duration")))

        if a:
            acodec = a.get("codec", "")
            label = core.AUDIO_DISPLAY.get(acodec, acodec.upper())
            self.info_vars["audio"].set(f"{label} {a.get('sample_rate', 0)}Hz "
                                        f"{a.get('channels', 0)}ch")
        else:
            self.info_vars["audio"].set("无音轨")

        if kf_count:
            self.info_vars["gop"].set(f"{kf_count} 个 / 间隔≤{gop_max:.1f}s")
        else:
            self.info_vars["gop"].set("—")

        bsf = core.VIDEO_BSF.get(v.get("codec", ""))
        self.info_vars["bsf"].set(bsf or "无（仅 SDP）")
        self._refresh_hint()
        self._refresh_url()

        self._append_log(f"已加载 {os.path.basename(self.file_path)}："
                         f"{v.get('codec', '?').upper()} {v.get('width', 0)}×{v.get('height', 0)} "
                         f"{v.get('fps', 0):.2f}fps 时长 {core.fmt_duration(media.get('duration'))}",
                         "ok")

    def _refresh_hint(self):
        if not self.media or not self.media.get("video"):
            return
        v = self.media["video"]
        codec = v.get("codec", "")
        if codec not in core.VIDEO_BSF:
            self.lbl_hint.config(
                text=f"⚠ {codec.upper() or '该编码'} 没有 annexb 滤镜，只能靠 SDP 传参数集。"
                     f"部分播放器可能花屏，建议用 H.264/H.265 源。", fg=C_RED)
        elif codec == "hevc":
            self.lbl_hint.config(
                text="⚠ HEVC over RTSP 部分播放器（含 ffmpeg）拉流兼容性差，"
                     "优先用 VLC / 海康大华设备验证。", fg=C_YELLOW)
        else:
            self.lbl_hint.config(text="", fg=C_DIM)
        self._refresh_plan()

    def _refresh_plan(self):
        if not self.media:
            return
        _, notes = core.build_push_args(
            self.bins.get("ffmpeg") or "", self.media, self.file_path, "rtsp://x/y",
            loop=self.var_loop.get(), audio_mode=self.var_audio.get())
        self.lbl_plan.config(text=f"视频：{notes['video']}\n音频：{notes['audio']}\n"
                                  f"参数集：{notes['spspps']}")

    # ------------------------------------------------------------------
    # 地址
    # ------------------------------------------------------------------
    def _current_url(self) -> str:
        """实际推流地址：固定走 127.0.0.1，不受多网卡/VPN 影响。"""
        port = self._port()
        return f"rtsp://127.0.0.1:{port}/{self._path_name()}"

    def _share_url(self) -> str:
        """给别人用的地址：本机局域网 IP。"""
        port = self._port()
        ips = core.local_ipv4_list()
        host = ips[0] if ips else "<本机IP>"
        return f"rtsp://{host}:{port}/{self._path_name()}"

    def _refresh_share(self):
        if not getattr(self, "lbl_share", None):
            return
        ips = core.local_ipv4_list()
        if not ips:
            self.lbl_share.config(text="分享地址：未检测到局域网 IP（仅本机可用）", fg=C_DIM)
            return
        extra = f"（本机共 {len(ips)} 个地址）" if len(ips) > 1 else ""
        text = f"别人用这个：{self._share_url()}{extra}"

        # 防火墙没放行时，别的机器连不上——直接把原因写在地址旁边，
        # 否则用户只会看到「我这边推得好好的，对面就是连不上」。
        if self.server.running and not getattr(self.server, "_fw_ok", True):
            self.lbl_share.config(text=text + "   ⚠ 防火墙未放行，局域网可能连不上",
                                  fg=C_ACCENT)
            return
        self.lbl_share.config(text=text, fg=C_ACCENT)

    def _path_name(self) -> str:
        name = (getattr(self, "var_pathname", None).get()
                if getattr(self, "var_pathname", None) else
                (self.cfg.get("path_name") or "mystream"))
        return core.normalize_path_name(name)

    def _port(self) -> int:
        try:
            return int(self.var_port.get())
        except (ValueError, AttributeError):
            return 8554

    def _refresh_url(self):
        self.ent_url.delete(0, "end")
        self.ent_url.insert(0, self._current_url())
        self._warn_path_name()
        self._refresh_share()

    def _warn_path_name(self):
        """流名称含中文/空格等字符时明确告知用户被改写了，别让他蒙在鼓里。"""
        raw = ""
        if getattr(self, "var_pathname", None):
            raw = self.var_pathname.get()
        clean = core.normalize_path_name(raw)
        if raw.strip() and not core.path_name_ok(raw):
            self.lbl_pn_hint.config(
                text=f"流名称含 RTSP 不支持的字符，已自动改为 “{clean}”", fg=C_YELLOW)
        else:
            self.lbl_pn_hint.config(text="", fg=C_DIM)

    # ------------------------------------------------------------------
    # 服务器
    # ------------------------------------------------------------------
    def on_toggle_server(self):
        if self.server.running:
            self.server.stop()
            self.btn_server.config(text="启动服务器")
            self._refresh_url()
            return

        port = self._port()
        self.btn_server.config(text="启动中…", state="disabled")
        self._append_log(f"正在启动 MediaMTX（端口 {port}）…", "dim")

        def work():
            ok, msg = self.server.start(port=port)
            self._ui(self._server_started, ok, msg)

        threading.Thread(target=work, daemon=True).start()

    def _server_started(self, ok, msg):
        self.btn_server.config(state="normal")
        if ok:
            self.btn_server.config(text="停止服务器")
            self._append_log(msg, "ok")
        else:
            self.btn_server.config(text="启动服务器")
            self._append_log(msg, "err")
            messagebox.showerror("服务器启动失败", msg)
        self._refresh_url()

    def _set_server_state(self, ok, msg):
        self._server_on = ok
        if ok:
            self.lbl_server.config(text="● 运行中", fg=C_GREEN)
            self.btn_server.config(text="停止服务器")
            self._poll_readers()
        else:
            self.lbl_server.config(text="● 未启动", fg=C_DIM)
            self.btn_server.config(text="启动服务器")
            self.lbl_readers.config(text="")

    def _poll_readers(self):
        """每 2 秒刷新一次在线拉流数（解析 mediamtx 日志里的 session）。"""
        if not self.server.running:
            self.lbl_readers.config(text="")
            return
        n = self.server.reader_count
        if n > 0:
            self.lbl_readers.config(text=f"在线拉流 {n} 路", fg=C_GREEN)
        else:
            self.lbl_readers.config(text="等待拉流…", fg=C_DIM)
        self.root.after(2000, self._poll_readers)

    # ------------------------------------------------------------------
    # 推流
    # ------------------------------------------------------------------
    def _build_args(self):
        media = self.media
        if not media or not media.get("video"):
            return None, "请先选择一个视频文件"
        url = (self.ent_url.get() or "").strip()
        if not url.lower().startswith("rtsp://"):
            return None, "推流地址必须以 rtsp:// 开头"
        start_sec = core.parse_timecode(self.var_start.get())
        if (self.var_start.get() or "").strip() and start_sec is None:
            return None, "起始时间格式不对，示例：00:01:30"
        dur = media.get("duration") or 0
        if start_sec and dur and start_sec >= dur:
            return None, f"起始时间超出视频时长（{core.fmt_duration(dur)}）"

        args, notes = core.build_push_args(
            self.bins.get("ffmpeg") or "", media, self.file_path, url,
            transport="tcp", loop=self.var_loop.get(),
            start_sec=start_sec, audio_mode=self.var_audio.get())
        return args, notes

    def on_toggle_push(self):
        if self.pusher.busy:
            self.btn_push.config(state="disabled", text="停止中…")
            threading.Thread(target=self._stop_push_worker, daemon=True).start()
            return

        args, notes = self._build_args()
        if args is None:
            messagebox.showwarning("提示", notes)
            return

        # 端口/循环这些 tkinter 变量只能在主线程读，先取出来
        port = self._port()
        auto_retry = bool(self.var_loop.get())

        # 启动服务器最多要等 8 秒，放后台线程，别把窗口卡死
        self.btn_push.config(state="disabled", text="启动中…")
        self.lbl_status.config(text="正在准备推流…", fg=C_YELLOW)
        threading.Thread(
            target=self._start_push_worker,
            args=(args, notes, port, auto_retry), daemon=True).start()

    def _start_push_worker(self, args, notes, port, auto_retry):
        """后台线程：必要时自动拉起内置服务器，然后通知主线程真正开推。"""
        if not self.server.running:
            self._ui(self._append_log, "内置服务器未运行，先自动启动…", "dim")
            ok, msg = self.server.start(port=port)
            if not ok:
                self._ui(self._push_start_failed, msg, "服务器启动失败")
                return
        self._ui(self._start_push_now, args, notes, auto_retry)

    def _push_start_failed(self, msg, title):
        self.btn_push.config(state="normal", text="● 开始推流", style="Accent.TButton")
        self.lbl_status.config(text="就绪", fg=C_DIM)
        self._append_log(msg, "err")
        messagebox.showerror(title, msg)

    def _start_push_now(self, args, notes, auto_retry):
        self._append_log("推流命令：" + " ".join(
            f'"{a}"' if " " in a else a for a in args[1:]), "dim")
        self._append_log(f"视频 {notes['video']}；{notes['audio']}；{notes['spspps']}", "dim")
        if auto_retry:
            self._append_log("已开启循环推流：播完自动从头再来，"
                             "并且断开后会自动重连，不用再点开始。", "ok")

        # 循环模式下顺带开自动重连：断网 / 服务器重启 / 被踢都能自己爬起来
        ok, msg = self.pusher.start(args, auto_retry=auto_retry)
        if not ok:
            self.btn_push.config(state="normal", text="● 开始推流", style="Accent.TButton")
            self.lbl_status.config(text="就绪", fg=C_DIM)
            self._append_log(msg, "err")
            messagebox.showerror("推流失败", msg)
            return

        self._pushing = True
        self._prog = {}
        self.btn_push.config(text="■ 停止推流", style="Danger.TButton", state="normal")
        self.lbl_status.config(text=f"正在推流 → {self.ent_url.get()}", fg=C_GREEN)
        self.pbar["value"] = 0
        self._save_cfg()

    def _stop_push_worker(self):
        msg = self.pusher.stop()
        self._ui(self._after_stop, msg)

    def _after_stop(self, msg):
        self._pushing = False
        self.btn_push.config(text="● 开始推流", style="Accent.TButton", state="normal")
        self.lbl_status.config(text=f"已停止（{msg}）", fg=C_DIM)
        self.lbl_stat2.config(text="")
        self.pbar["value"] = 0
        self._append_log(f"推流已停止：{msg}", "warn")

    def _on_progress(self, d: dict):
        # 自动重连期间 ffmpeg 不在，进度事件是特殊标记
        prog = d.get("progress")
        if prog == "retrying":
            self._on_retrying("推流断开，正在自动重连…")
            return
        if prog == "reconnected":
            self._pushing = True
            self.btn_push.config(text="■ 停止推流", style="Danger.TButton", state="normal")
            self.lbl_status.config(text=f"已重连，正在推流 → {self.ent_url.get()}", fg=C_GREEN)
            return

        self._prog.update(d)
        key, val = next(iter(d.items()))
        if key in ("out_time_us", "out_time_ms"):
            try:
                us = int(val)
            except ValueError:
                return
            sec = us / 1_000_000.0
            dur = (self.media or {}).get("duration") or 0
            fps = self._prog.get("fps", "")
            br = self._prog.get("bitrate", "")
            sp = self._prog.get("speed", "")
            if dur > 0:
                if self.var_loop.get():
                    # 循环推流时 out_time 会一直累加，不能直接拿去比时长，
                    # 否则第一轮播完进度条就钉在 100% 不动，看起来像"推完了"。
                    # 换算成「第几轮 + 本轮内的进度」，用户一眼就知道还在循环。
                    round_no = int(sec // dur) + 1
                    inner = sec - (round_no - 1) * dur
                    pct = min(100.0, inner / dur * 100.0)
                    self.pbar["value"] = pct * 10
                    self.lbl_stat2.config(
                        text=f"循环第 {round_no} 轮  "
                             f"{core.fmt_duration(inner)} / {core.fmt_duration(dur)}  "
                             f"({pct:.1f}%)   {fps} fps   {br}   速度 {sp}")
                else:
                    pct = min(100.0, sec / dur * 100.0)
                    self.pbar["value"] = pct * 10
                    self.lbl_stat2.config(
                        text=f"进度 {core.fmt_duration(sec)} / {core.fmt_duration(dur)}  "
                             f"({pct:.1f}%)   {fps} fps   {br}   速度 {sp}")
            else:
                self.lbl_stat2.config(text=f"已推 {core.fmt_duration(sec)}  {br}")

    def _on_push_exit(self, code):
        was = self._pushing
        self._pushing = False
        self.btn_push.config(text="● 开始推流", style="Accent.TButton", state="normal")
        if code == 0:
            self.lbl_status.config(text="推流结束（文件已播完）", fg=C_DIM)
            self._append_log("推流正常结束", "ok")
        else:
            self.lbl_status.config(text=f"推流异常退出（代码 {code}）", fg=C_RED)
            self._append_log(f"ffmpeg 退出代码 {code}，请查看上方日志", "err")
        self.lbl_stat2.config(text="")
        if not was:
            self.pbar["value"] = 0

    def _on_retrying(self, msg: str):
        """自动重连期间的状态提示：按钮保持「停止」，别让用户以为已经停了。"""
        self.lbl_status.config(text=msg, fg=C_YELLOW)
        self.btn_push.config(text="■ 停止推流", style="Danger.TButton", state="normal")

    # ------------------------------------------------------------------
    # 验证 / 预览 / 复制
    # ------------------------------------------------------------------
    def on_verify(self):
        if not self.pusher.running:
            messagebox.showinfo("提示", "请先开始推流，再验证。")
            return
        url = (self.ent_url.get() or "").strip()
        codec = ((self.media or {}).get("video") or {}).get("codec", "h264")
        self.btn_verify.config(state="disabled", text="验证中…")
        self._append_log(f"正在拉流验证（{codec}）…", "dim")

        def work():
            res = core.verify_stream(self.bins.get("ffmpeg") or "", url, codec,
                                     seconds=4.0)
            self._ui(self._verify_done, res, codec)

        threading.Thread(target=work, daemon=True).start()

    def _verify_done(self, res, codec):
        self.btn_verify.config(state="normal", text="验证 SPS/PPS")
        if not res.get("ok"):
            self._append_log(f"验证失败：{res.get('error', '')}", "err")
            messagebox.showerror("验证失败", res.get("error", "未知错误"))
            return
        idr, good = res["idr"], res["idr_with_params"]
        need = "SPS+PPS" if codec != "hevc" else "VPS+SPS+PPS"
        if idr == 0:
            self._append_log(f"拉流成功但 4 秒内没抓到 IDR（关键帧间隔可能偏大），"
                             f"共 {res['total']} 个 NAL", "warn")
            messagebox.showwarning("验证结果", "拉流正常，但短时间内没有关键帧。")
            return
        if good == idr:
            msg = f"✅ 通过：{idr} 个 IDR 全部自带 {need}"
            self._append_log(msg + f"（共 {res['total']} 个 NAL，{core.fmt_size(res['bytes'])}）", "ok")
            messagebox.showinfo("验证通过", msg + "\n\n每个关键帧都能独立解码，"
                                              "播放器从任意 IDR 接入都不会花屏。")
        else:
            msg = f"⚠ {idr} 个 IDR 中只有 {good} 个带 {need}"
            self._append_log(msg, "warn")
            messagebox.showwarning("验证结果", msg + "\n\n源文件的参数集可能不是每个关键帧都重复，"
                                                 "这通常是源本身的问题。")

    def on_play(self):
        ffplay = self.bins.get("ffplay")
        if not ffplay:
            messagebox.showwarning("提示", "找不到 ffplay.exe，可用 VLC 打开该地址。")
            return
        url = (self.ent_url.get() or "").strip()
        if not url:
            return
        try:
            proc = subprocess.Popen([ffplay, "-rtsp_transport", "tcp", "-fflags", "nobuffer",
                                     "-flags", "low_delay", "-window_title",
                                     f"预览 - {url}", url],
                                    creationflags=core.CREATE_NO_WINDOW,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            core.assign_to_job(proc)
            self._append_log(f"已打开 ffplay 预览：{url}", "dim")
        except OSError as e:
            messagebox.showerror("预览失败", str(e))

    def on_copy_url(self):
        url = self.ent_url.get()
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self._append_log(f"已复制：{url}", "dim")

    def on_copy_cmd(self):
        args, notes = self._build_args()
        if args is None:
            messagebox.showwarning("提示", notes)
            return
        cmd = " ".join(f'"{a}"' if " " in a else a for a in args)
        self.root.clipboard_clear()
        self.root.clipboard_append(cmd)
        self._append_log("已复制完整 ffmpeg 命令行到剪贴板", "dim")

    # ------------------------------------------------------------------
    # 配置保存 & 关闭
    # ------------------------------------------------------------------
    def _save_cfg(self):
        self.cfg.update({
            "port": self._port(),
            "transport": "tcp",
            "loop": bool(self.var_loop.get()),
            "start": self.var_start.get(),
            "audio_mode": self.var_audio.get(),
            "path_name": self._path_name(),
        })
        core.save_settings(self.cfg)

    def _on_close(self):
        try:
            self._save_cfg()
            if self.pusher.running:
                self.pusher.stop(timeout=2.0)
            if self.server.running:
                self.server.stop()
        finally:
            self.root.destroy()


def _enable_dpi_awareness():
    """必须在创建 Tk 窗口之前调用，否则不生效，界面会被系统拉伸变糊。"""
    if os.name != "nt":
        return
    try:
        from ctypes import windll
        try:
            windll.shcore.SetProcessDpiAwareness(1)   # Win8.1+
        except Exception:
            windll.user32.SetProcessDPIAware()        # Win7 兜底
    except Exception:
        pass


def _set_window_icon(root):
    """窗口/任务栏图标。打包后 app.ico 就在 exe 旁边（build.py 会拷过去）。"""
    ico = os.path.join(core.app_root(), "app.ico")
    if not os.path.isfile(ico):
        ico = os.path.join(core.bundle_dir(), "app.ico")
    if os.path.isfile(ico):
        try:
            root.iconbitmap(default=ico)
        except Exception:
            pass


def main():
    _enable_dpi_awareness()
    root = tk.Tk()
    app = App(root)
    # 支持命令行直接带文件
    for arg in sys.argv[1:]:
        if os.path.isfile(arg):
            root.after(200, lambda p=arg: app.load_file(p))
            break
    root.mainloop()


if __name__ == "__main__":
    main()
