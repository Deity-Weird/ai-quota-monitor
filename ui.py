import concurrent.futures
import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw
import pystray

from config import AppConfig, load_config, save_config
from providers import ProviderStatus, QuotaBar, fetch_antigravity, fetch_codex, fetch_deepseek
from setup_helper import (
    ScanResult,
    launch_antigravity_setup,
    launch_codex_setup,
    scan_local_credentials,
)
from update import check_for_update

# Theme palette (modern dark slate)
BG_ROOT = "#0B0E14"
BG_HEADER = "#11151F"
BG_CARD = "#141925"
BG_CARD_HOVER = "#1B2232"
BORDER_ROOT = "#232B3E"
BORDER_CARD = "#232B3E"
BG_BTN_HOVER = "#232B3E"
BG_INPUT = "#0B0E14"
BORDER_FOCUS = "#38BDF8"
TRACK_COLOR = "#232B3E"
TEXT_PRIMARY = "#F1F5F9"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"

COLOR_OK = "#10B981"
COLOR_WARN = "#F59E0B"
COLOR_ERR = "#EF4444"
COLOR_IDLE = "#64748B"

PROVIDER_ACCENTS = {
    "deepseek": "#38BDF8",  # Sky blue
    "codex": "#34D399",     # Emerald/teal
    "gemini": "#A78BFA",    # Violet
    "claude": "#FB923C",    # Warm orange
}

FONT_FAMILY = "Microsoft YaHei UI"

# Foreground apps that keep the floating widget visible
FOREGROUND_TARGET_EXES = {
    "antigravity.exe",       # 反重力
    "deepseek harness.exe",  # DSH
    "dshweb.exe",            # DSH Web
    "dsh.exe",
    "chatgpt.exe",           # ChatGPT / Codex Desktop
    "codex.exe",             # Codex
}

# Desktop window classes in Windows Explorer
DESKTOP_WINDOW_CLASSES = {
    "progman",
    "workerw",
}

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040


def _apply_win11_style(win) -> None:
    """Round corners + dark border via DWM (Windows 11); silently ignored elsewhere."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        dwm = ctypes.windll.dwmapi
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        # COLORREF 0x00BBGGRR for #232B3E
        border = ctypes.c_uint(0x003E2B23)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border), ctypes.sizeof(border))
    except Exception:
        pass


class Tooltip:
    """Lightweight hover tooltip."""

    def __init__(self, widget, text: str, delay: int = 450):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._tip = None
        self._job = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self._job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._job:
            try:
                self.widget.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _show(self):
        if self._tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx()
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            tip.attributes("-topmost", True)
            tip.configure(bg=BORDER_ROOT)
            tk.Label(
                tip, text=self.text, bg="#1B2232", fg=TEXT_PRIMARY,
                font=(FONT_FAMILY, 8), padx=8, pady=3,
            ).pack(padx=1, pady=1)
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except Exception:
            self._tip = None

    def _hide(self, _e=None):
        self._cancel()
        if self._tip:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None


def _hover_bg(widget, normal: str, hover: str) -> None:
    widget.bind("<Enter>", lambda _e: widget.config(bg=hover), add="+")
    widget.bind("<Leave>", lambda _e: widget.config(bg=normal), add="+")


def _recolor_tree(widget, old: str, new: str) -> None:
    try:
        if str(widget.cget("bg")).lower() == old.lower():
            widget.config(bg=new)
    except tk.TclError:
        pass
    for child in widget.winfo_children():
        _recolor_tree(child, old, new)


def _style_entry(entry) -> None:
    entry.config(
        bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, relief="flat",
        highlightbackground=BORDER_ROOT, highlightcolor=BORDER_FOCUS, highlightthickness=1,
    )


def _get_foreground_app_info() -> Tuple[int, str, str, str]:
    """Return (pid, exe_basename_lower, window_title_lower, class_name_lower)."""
    if sys.platform != "win32":
        return 0, "", "", ""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0, "", "", ""

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)

        title_buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title_buf, 256)
        title = title_buf.value.lower()

        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        cls_name = cls_buf.value.lower()

        exe_name = ""
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_val)
        if hproc:
            try:
                size = wintypes.DWORD(1024)
                path_buf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, path_buf, ctypes.byref(size)):
                    exe_name = os.path.basename(path_buf.value).lower()
            finally:
                kernel32.CloseHandle(hproc)
        return pid_val, exe_name, title, cls_name
    except Exception:
        return 0, "", "", ""


def _bar_color(pct: float) -> str:
    if pct <= 20:
        return COLOR_ERR
    if pct <= 50:
        return COLOR_WARN
    return COLOR_OK


def _state_color(state: str) -> str:
    if state == "ok":
        return COLOR_OK
    if state == "warn":
        return COLOR_WARN
    if state == "error":
        return COLOR_ERR
    return COLOR_IDLE


def _create_tray_image() -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Dark circular badge
    draw.ellipse((4, 4, 60, 60), fill=(15, 18, 25, 255), outline=(56, 189, 248, 255), width=4)
    # Inner arc / gauge dots representing 3 models
    draw.ellipse((16, 26, 26, 36), fill=(56, 189, 248, 255))   # DeepSeek
    draw.ellipse((27, 17, 37, 27), fill=(52, 211, 153, 255))   # Codex
    draw.ellipse((38, 26, 48, 36), fill=(167, 139, 250, 255))  # Gemini
    # Bottom bar
    draw.rounded_rectangle((18, 42, 46, 48), radius=3, fill=(16, 185, 129, 255))
    return img


class ProgressBarCanvas(tk.Canvas):
    def __init__(self, master, pct: float, height: int = 7, bg: str = BG_CARD, **kwargs):
        super().__init__(
            master,
            height=height,
            bg=bg,
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        self._pct = max(0.0, min(100.0, pct))
        self._height = height
        self.bind("<Configure>", self._redraw)

    def set_pct(self, pct: float):
        self._pct = max(0.0, min(100.0, pct))
        self._redraw()

    def _draw_pill(self, x1, y1, x2, y2, color):
        r = (y2 - y1) / 2
        if x2 - x1 < 2 * r:
            if x2 > x1:
                self.create_oval(x1, y1, x2, y2, fill=color, outline="")
            return
        self.create_oval(x1, y1, x1 + 2 * r, y2, fill=color, outline="")
        self.create_oval(x2 - 2 * r, y1, x2, y2, fill=color, outline="")
        self.create_rectangle(x1 + r, y1, x2 - r, y2, fill=color, outline="")

    def _redraw(self, _event=None):
        self.delete("all")
        w = max(10, self.winfo_width())
        h = self._height
        # Track
        self._draw_pill(0, 0, w, h, TRACK_COLOR)
        # Fill
        fill_w = max(0, int(w * (self._pct / 100.0)))
        if fill_w > 0:
            fw = max(fill_w, h)
            color = _bar_color(self._pct)
            self._draw_pill(0, 0, fw, h, color)
            # Subtle specular highlight along the top
            hl = self._blend(color, "#FFFFFF", 0.28)
            r = h / 2
            if fw > 2 * r:
                self.create_line(r, 1, fw - r, 1, fill=hl)

    @staticmethod
    def _blend(c1: str, c2: str, t: float) -> str:
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02X%02X%02X" % tuple(int(x + (y - x) * t) for x, y in zip(a, b))


class SettingsDialog(tk.Toplevel):
    def __init__(self, parent: "QuotaMonitorApp", cfg: AppConfig, on_save):
        super().__init__(parent.root)
        self.title("AI 额度监控 - 设置")
        self.configure(bg=BG_ROOT)
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.after(60, lambda: _apply_win11_style(self))
        self.cfg = cfg
        self.on_save = on_save

        self._vars: Dict[str, tk.Variable] = {}
        self._build_ui()
        self.update_idletasks()
        # Center on screen
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        ww = self.winfo_width()
        wh = self.winfo_height()
        self.geometry(f"+{(sw - ww) // 2}+{(sh - wh) // 2}")
        self.grab_set()
        self.focus_force()

    def _add_section(self, parent, title: str, accent: str):
        frame = tk.Frame(parent, bg=BG_CARD, highlightbackground=BORDER_CARD, highlightthickness=1)
        frame.pack(fill="x", pady=(0, 12))
        hdr = tk.Frame(frame, bg=BG_CARD)
        hdr.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(hdr, text="●", fg=accent, bg=BG_CARD, font=(FONT_FAMILY, 9)).pack(side="left")
        tk.Label(hdr, text=title, fg=TEXT_PRIMARY, bg=BG_CARD, font=(FONT_FAMILY, 10, "bold")).pack(side="left", padx=(6, 0))
        body = tk.Frame(frame, bg=BG_CARD)
        body.pack(fill="x", padx=14, pady=(0, 12))
        return body

    def _add_entry(self, parent, label: str, key: str, value: str, secret: bool = False, browse: bool = False):
        row = tk.Frame(parent, bg=BG_CARD)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, fg=TEXT_SECONDARY, bg=BG_CARD, font=(FONT_FAMILY, 9), width=16, anchor="w").pack(side="left")

        var = tk.StringVar(value=value)
        self._vars[key] = var
        entry = tk.Entry(
            row,
            textvariable=var,
            font=("Consolas", 9),
            show="•" if secret else "",
            width=36,
        )
        _style_entry(entry)
        entry.pack(side="left", fill="x", expand=True, ipady=4)

        if secret:
            def _toggle(e=entry):
                e.config(show="" if e.cget("show") else "•")
            tk.Button(
                row, text="显/隐", command=_toggle,
                bg="#22293A", fg=TEXT_SECONDARY, activebackground="#2C354A",
                activeforeground=TEXT_PRIMARY, relief="flat", font=(FONT_FAMILY, 8), padx=6
            ).pack(side="left", padx=(4, 0))

        if browse:
            def _pick(v=var):
                path = filedialog.askopenfilename(
                    parent=self,
                    title=f"选择 {label}",
                    filetypes=[("JSON 文件", "*.json"), ("所有文件", "*.*")],
                )
                if path:
                    v.set(path)
            tk.Button(
                row, text="浏览", command=_pick,
                bg="#22293A", fg=TEXT_SECONDARY, activebackground="#2C354A",
                activeforeground=TEXT_PRIMARY, relief="flat", font=(FONT_FAMILY, 8), padx=6
            ).pack(side="left", padx=(4, 0))

    def _build_ui(self):
        container = tk.Frame(self, bg=BG_ROOT, padx=16, pady=14)
        container.pack(fill="both", expand=True)

        # Auto-discovery & one-click token setup wizard
        wiz = self._add_section(container, "一键检测与安装令牌（Codex / 反重力）", "#38BDF8")
        self._scan_status_lbl = tk.Label(
            wiz,
            text="点击「自动扫描」查找本机已有的 Codex 与反重力凭证，或一键安装/登录。",
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            font=(FONT_FAMILY, 8),
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self._scan_status_lbl.pack(fill="x", pady=(0, 6))

        wiz_btns = tk.Frame(wiz, bg=BG_CARD)
        wiz_btns.pack(fill="x")
        tk.Button(
            wiz_btns, text="🔍 自动扫描并填入", command=self._run_auto_scan,
            bg="#1E3A5F", fg="#E0F2FE", activebackground="#254C7E",
            activeforeground="#FFFFFF", relief="flat", font=(FONT_FAMILY, 8, "bold"), padx=10, pady=4, cursor="hand2"
        ).pack(side="left")
        tk.Button(
            wiz_btns, text="⚡ 安装 / 登录 Codex", command=self._install_codex,
            bg="#143D33", fg="#D1FAE5", activebackground="#1B5244",
            activeforeground="#FFFFFF", relief="flat", font=(FONT_FAMILY, 8), padx=10, pady=4, cursor="hand2"
        ).pack(side="left", padx=(6, 0))
        tk.Button(
            wiz_btns, text="⚡ 安装 / 登录反重力 (agy)", command=self._install_agy,
            bg="#2E2252", fg="#EDE9FE", activebackground="#3F2E70",
            activeforeground="#FFFFFF", relief="flat", font=(FONT_FAMILY, 8), padx=10, pady=4, cursor="hand2"
        ).pack(side="left", padx=(6, 0))

        # DeepSeek
        ds = self._add_section(container, "DeepSeek 余额", PROVIDER_ACCENTS["deepseek"])
        self._add_entry(ds, "API Key", "deepseek_api_key", self.cfg.deepseek_api_key, secret=True)

        # Codex
        cx = self._add_section(container, "Codex (GPT Plus / Pro 额度)", PROVIDER_ACCENTS["codex"])
        self._add_entry(cx, "auth.json 路径", "codex_auth_path", self.cfg.codex_auth_path, browse=True)
        self._add_entry(cx, "手动 Token (可选)", "codex_access_token", self.cfg.codex_access_token, secret=True)
        self._add_entry(cx, "Account ID (可选)", "codex_account_id", self.cfg.codex_account_id)

        # Gemini
        gm = self._add_section(container, "Gemini Pro 额度", PROVIDER_ACCENTS["gemini"])
        self._add_entry(gm, "oauth_creds.json", "gemini_oauth_path", self.cfg.gemini_oauth_path, browse=True)
        self._add_entry(gm, "OAuth Token (可选)", "gemini_access_token", self.cfg.gemini_access_token, secret=True)
        self._add_entry(gm, "Project ID (可选)", "gemini_project_id", self.cfg.gemini_project_id)
        self._add_entry(gm, "API Key (备用)", "gemini_api_key", self.cfg.gemini_api_key, secret=True)

        # General
        gen = self._add_section(container, "通用设置", TEXT_SECONDARY)
        row1 = tk.Frame(gen, bg=BG_CARD)
        row1.pack(fill="x", pady=3)
        tk.Label(row1, text="自动刷新间隔 (秒)", fg=TEXT_SECONDARY, bg=BG_CARD, font=(FONT_FAMILY, 9), width=16, anchor="w").pack(side="left")
        interval_var = tk.StringVar(value=str(self.cfg.refresh_interval_sec))
        self._vars["refresh_interval_sec"] = interval_var
        interval_entry = tk.Entry(row1, textvariable=interval_var, font=("Consolas", 9), width=8)
        _style_entry(interval_entry)
        interval_entry.pack(side="left", ipady=3)

        top_var = tk.BooleanVar(value=self.cfg.always_on_top)
        self._vars["always_on_top"] = top_var
        tk.Checkbutton(
            row1, text="悬浮窗置顶", variable=top_var,
            bg=BG_CARD, fg=TEXT_PRIMARY, selectcolor="#0D1017",
            activebackground=BG_CARD, activeforeground=TEXT_PRIMARY,
            font=(FONT_FAMILY, 9)
        ).pack(side="left", padx=(20, 0))

        row_fg = tk.Frame(gen, bg=BG_CARD)
        row_fg.pack(fill="x", pady=(4, 2))
        fg_var = tk.BooleanVar(value=self.cfg.auto_hide_by_foreground)
        self._vars["auto_hide_by_foreground"] = fg_var
        tk.Checkbutton(
            row_fg, text="仅在桌面 / 反重力 / DSH / Codex 在前台时显示（切到其他软件自动隐藏）", variable=fg_var,
            bg=BG_CARD, fg=TEXT_PRIMARY, selectcolor="#0D1017",
            activebackground=BG_CARD, activeforeground=TEXT_PRIMARY,
            font=(FONT_FAMILY, 9)
        ).pack(side="left")

        row_edge = tk.Frame(gen, bg=BG_CARD)
        row_edge.pack(fill="x", pady=(2, 2))
        edge_var = tk.BooleanVar(value=self.cfg.edge_auto_hide)
        self._vars["edge_auto_hide"] = edge_var
        tk.Checkbutton(
            row_edge, text="贴近屏幕边缘自动收起（仿 QQ 贴边隐藏，鼠标碰边滑出）", variable=edge_var,
            bg=BG_CARD, fg=TEXT_PRIMARY, selectcolor=BG_INPUT,
            activebackground=BG_CARD, activeforeground=TEXT_PRIMARY,
            font=(FONT_FAMILY, 9)
        ).pack(side="left")

        row2 = tk.Frame(gen, bg=BG_CARD)
        row2.pack(fill="x", pady=(6, 2))
        tk.Label(row2, text="窗口透明度", fg=TEXT_SECONDARY, bg=BG_CARD, font=(FONT_FAMILY, 9), width=16, anchor="w").pack(side="left")
        op_var = tk.DoubleVar(value=self.cfg.opacity)
        self._vars["opacity"] = op_var
        tk.Scale(
            row2, from_=0.55, to=1.0, resolution=0.01, orient="horizontal",
            variable=op_var, bg=BG_CARD, fg=TEXT_SECONDARY, troughcolor=TRACK_COLOR,
            highlightthickness=0, length=220, showvalue=True, font=("Consolas", 8)
        ).pack(side="left")

        # Action buttons
        btns = tk.Frame(container, bg=BG_ROOT)
        btns.pack(fill="x", pady=(8, 0))
        cancel_btn = tk.Button(
            btns, text="取消", command=self.destroy,
            bg="#1B2232", fg=TEXT_SECONDARY, activebackground=BG_BTN_HOVER,
            activeforeground=TEXT_PRIMARY, relief="flat", bd=0, font=(FONT_FAMILY, 9),
            padx=18, pady=6, cursor="hand2"
        )
        cancel_btn.pack(side="right", padx=(8, 0))
        _hover_bg(cancel_btn, "#1B2232", BG_BTN_HOVER)
        save_btn = tk.Button(
            btns, text="保存并立即刷新", command=self._save,
            bg="#2563EB", fg="#FFFFFF", activebackground="#1D4ED8",
            activeforeground="#FFFFFF", relief="flat", bd=0, font=(FONT_FAMILY, 9, "bold"),
            padx=20, pady=6, cursor="hand2"
        )
        save_btn.pack(side="right")
        _hover_bg(save_btn, "#2563EB", "#3B82F6")

    def _run_auto_scan(self):
        self._scan_status_lbl.config(text="正在扫描本机 Codex 令牌与反重力 (agy) 环境...", fg="#38BDF8")

        def _work():
            res = scan_local_credentials()
            self.after(0, lambda: self._apply_scan_result(res))

        threading.Thread(target=_work, daemon=True).start()

    def _apply_scan_result(self, res: ScanResult):
        lines = []
        if res.codex_auth_path:
            self._vars["codex_auth_path"].set(res.codex_auth_path)
            if res.codex_has_token:
                lines.append(f"Codex: ✅ 已自动找到有效凭证 ({res.codex_auth_path})")
            else:
                lines.append("Codex: ⚠️ 找到 auth.json 但缺少令牌，请点击「安装 / 登录 Codex」")
        else:
            lines.append("Codex: ❌ 未找到 auth.json，请点击「安装 / 登录 Codex」完成登录")

        if res.agy_ready:
            lines.append(f"反重力: ✅ {res.agy_detail}")
        else:
            lines.append(f"反重力: ⚠️ {res.agy_detail}，可点击「安装 / 登录反重力 (agy)」")

        if res.deepseek_env_key and not self._vars["deepseek_api_key"].get().strip():
            self._vars["deepseek_api_key"].set(res.deepseek_env_key)
            lines.append("DeepSeek: ✅ 已从系统环境变量自动填入 API Key")

        self._scan_status_lbl.config(text="\n".join(lines), fg=TEXT_PRIMARY)

    def _install_codex(self):
        self._scan_status_lbl.config(
            text="已弹出 PowerShell 窗口进行 Codex 安装/登录；完成后点击「自动扫描并填入」即可。",
            fg="#34D399",
        )
        launch_codex_setup()

    def _install_agy(self):
        self._scan_status_lbl.config(
            text="已弹出 PowerShell 窗口进行反重力 (agy) 安装/检测；完成后点击「自动扫描并填入」即可。",
            fg="#A78BFA",
        )
        launch_antigravity_setup()

    def _save(self):
        try:
            interval = max(15, int(self._vars["refresh_interval_sec"].get().strip()))
        except Exception:
            interval = 60

        self.cfg.deepseek_api_key = self._vars["deepseek_api_key"].get().strip()
        self.cfg.codex_auth_path = self._vars["codex_auth_path"].get().strip()
        self.cfg.codex_access_token = self._vars["codex_access_token"].get().strip()
        self.cfg.codex_account_id = self._vars["codex_account_id"].get().strip()
        self.cfg.gemini_oauth_path = self._vars["gemini_oauth_path"].get().strip()
        self.cfg.gemini_access_token = self._vars["gemini_access_token"].get().strip()
        self.cfg.gemini_project_id = self._vars["gemini_project_id"].get().strip()
        self.cfg.gemini_api_key = self._vars["gemini_api_key"].get().strip()
        self.cfg.refresh_interval_sec = interval
        self.cfg.always_on_top = bool(self._vars["always_on_top"].get())
        self.cfg.auto_hide_by_foreground = bool(self._vars["auto_hide_by_foreground"].get())
        self.cfg.edge_auto_hide = bool(self._vars["edge_auto_hide"].get())
        self.cfg.opacity = float(self._vars["opacity"].get())

        save_config(self.cfg)
        self.destroy()
        self.on_save()


class QuotaMonitorApp:
    def __init__(self):
        self.cfg = load_config()
        self.statuses: List[ProviderStatus] = [
            ProviderStatus(key="deepseek", name="DeepSeek", badge="API", headline="加载中...", compact_text="..."),
            ProviderStatus(key="codex", name="Codex (GPT)", badge="PLUS/PRO", headline="加载中...", compact_text="..."),
            ProviderStatus(key="gemini", name="Gemini", badge="反重力", headline="加载中...", compact_text="..."),
            ProviderStatus(key="claude", name="Claude", badge="反重力", headline="加载中...", compact_text="..."),
        ]
        self._refreshing = False
        self._last_updated = 0.0
        self._next_refresh_at = 0.0
        self._drag_x = 0
        self._drag_y = 0
        self._dragging = False
        self._visible = True
        self._manual_hidden = False
        self._non_target_ticks = 0
        self._docked_edge: Optional[str] = None  # "left" | "right" | "top" | None
        self._edge_tucked = False
        self._edge_outside_ticks = 0
        self._anim_after_id: Optional[str] = None
        self._own_pid = os.getpid()
        self._settings_win: Optional[SettingsDialog] = None
        self._tray_icon: Optional[pystray.Icon] = None
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=3)

        self.root = tk.Tk()
        self.root.title("AI 额度监控")
        self.root.configure(bg=BG_ROOT)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", self.cfg.always_on_top)
        self.root.attributes("-alpha", self.cfg.opacity)
        self.root.after(80, lambda: _apply_win11_style(self.root))

        # Outer border container
        self.outer = tk.Frame(
            self.root,
            bg=BG_ROOT,
            highlightbackground=BORDER_ROOT,
            highlightthickness=1,
        )
        self.outer.pack(fill="both", expand=True)

        self._build_layout()
        self._position_window()
        self._start_tray()

        # Start first refresh, periodic tick, foreground watcher, and QQ-style edge dock watcher
        self.trigger_refresh()
        self.root.after(1000, self._tick)
        self.root.after(300, self._check_foreground)
        self.root.after(120, self._poll_edge_dock)

    def _position_window(self):
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        ww = self.root.winfo_reqwidth()
        wh = self.root.winfo_reqheight()

        if 0 <= self.cfg.window_x <= sw - 60 and 0 <= self.cfg.window_y <= sh - 50:
            x, y = self.cfg.window_x, self.cfg.window_y
        else:
            x = sw - ww - 24
            y = 48
        self.root.geometry(f"+{x}+{y}")
        if self.cfg.edge_auto_hide:
            self._detect_dock_edge(x, y, ww, sw, snap=False)

    def _bind_drag(self, widget):
        widget.bind("<ButtonPress-1>", self._on_drag_start)
        widget.bind("<B1-Motion>", self._on_drag_move)
        widget.bind("<ButtonRelease-1>", self._on_drag_end)

    def _cancel_anim(self):
        if self._anim_after_id is not None:
            try:
                self.root.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def _animate_to(self, target_x: int, target_y: int, steps: int = 7):
        self._cancel_anim()
        try:
            start_x = self.root.winfo_x()
            start_y = self.root.winfo_y()
        except tk.TclError:
            return
        if abs(target_x - start_x) <= 1 and abs(target_y - start_y) <= 1:
            self.root.geometry(f"+{int(target_x)}+{int(target_y)}")
            return

        def _step(i: int):
            t = i / float(steps)
            ease = 1.0 - (1.0 - t) ** 3
            cx = int(round(start_x + (target_x - start_x) * ease))
            cy = int(round(start_y + (target_y - start_y) * ease))
            try:
                self.root.geometry(f"+{cx}+{cy}")
            except tk.TclError:
                self._anim_after_id = None
                return
            if i < steps:
                self._anim_after_id = self.root.after(15, lambda: _step(i + 1))
            else:
                self._anim_after_id = None

        _step(1)

    def _detect_dock_edge(self, x: int, y: int, ww: int, sw: int, snap: bool = True) -> Tuple[int, int]:
        threshold = 20 if snap else 4
        if x <= threshold:
            self._docked_edge = "left"
            return (0, max(0, y)) if snap else (x, y)
        if x + ww >= sw - threshold:
            self._docked_edge = "right"
            return (sw - ww, max(0, y)) if snap else (x, y)
        if y <= threshold:
            self._docked_edge = "top"
            return (max(0, min(sw - ww, x)), 0) if snap else (x, y)
        self._docked_edge = None
        return x, y

    def _edge_coords(self, tucked: bool) -> Tuple[int, int]:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        ww = max(self.root.winfo_width(), self.root.winfo_reqwidth())
        wh = max(self.root.winfo_height(), self.root.winfo_reqheight())
        peek = 6
        base_x = max(0, min(sw - ww, self.cfg.window_x if self.cfg.window_x >= 0 else self.root.winfo_x()))
        base_y = max(0, min(sh - wh, self.cfg.window_y if self.cfg.window_y >= 0 else self.root.winfo_y()))

        if self._docked_edge == "right":
            return (sw - peek if tucked else sw - ww), base_y
        if self._docked_edge == "left":
            return (-ww + peek if tucked else 0), base_y
        if self._docked_edge == "top":
            return base_x, (-wh + peek if tucked else 0)
        return base_x, base_y

    def _tuck_to_edge(self, animate: bool = True):
        if not self._docked_edge or self._edge_tucked:
            return
        self._edge_tucked = True
        tx, ty = self._edge_coords(tucked=True)
        if animate:
            self._animate_to(tx, ty)
        else:
            self.root.geometry(f"+{tx}+{ty}")

    def _untuck_from_edge(self, animate: bool = True):
        if not self._docked_edge or not self._edge_tucked:
            return
        self._edge_tucked = False
        tx, ty = self._edge_coords(tucked=False)
        if animate:
            self._animate_to(tx, ty)
        else:
            self.root.geometry(f"+{tx}+{ty}")

    def _poll_edge_dock(self):
        try:
            if (
                self.cfg.edge_auto_hide
                and self._docked_edge
                and self._visible
                and not self._dragging
                and not (self._settings_win and self._settings_win.winfo_exists())
            ):
                px, py = self.root.winfo_pointerxy()
                wx, wy = self.root.winfo_x(), self.root.winfo_y()
                ww = max(self.root.winfo_width(), self.root.winfo_reqwidth())
                wh = max(self.root.winfo_height(), self.root.winfo_reqheight())
                margin = 6
                inside = (wx - margin <= px <= wx + ww + margin) and (wy - margin <= py <= wy + wh + margin)
                if inside:
                    self._edge_outside_ticks = 0
                    if self._edge_tucked:
                        self._untuck_from_edge(animate=True)
                else:
                    self._edge_outside_ticks += 1
                    if self._edge_outside_ticks >= 5 and not self._edge_tucked:
                        self._tuck_to_edge(animate=True)
        except Exception:
            pass
        self.root.after(90, self._poll_edge_dock)

    def _on_drag_start(self, event):
        self._cancel_anim()
        self._dragging = True
        self._edge_tucked = False
        self._edge_outside_ticks = 0
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag_move(self, event):
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _on_drag_end(self, _event):
        self._dragging = False
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        ww = max(self.root.winfo_width(), self.root.winfo_reqwidth())
        wh = max(self.root.winfo_height(), self.root.winfo_reqheight())
        x = max(0, min(sw - ww, self.root.winfo_x()))
        y = max(0, min(sh - wh, self.root.winfo_y()))
        if self.cfg.edge_auto_hide:
            x, y = self._detect_dock_edge(x, y, ww, sw, snap=True)
        else:
            self._docked_edge = None
        self.root.geometry(f"+{x}+{y}")
        self.cfg.window_x = x
        self.cfg.window_y = y
        save_config(self.cfg)

    def _clear_outer(self):
        for child in self.outer.winfo_children():
            child.destroy()

    def _build_layout(self):
        self._clear_outer()
        if self.cfg.compact_mode:
            self._build_compact_ui()
        else:
            self._build_full_ui()
        self.root.update_idletasks()
        if self._docked_edge and self.cfg.edge_auto_hide:
            tx, ty = self._edge_coords(tucked=self._edge_tucked)
            self.root.geometry(f"+{tx}+{ty}")

    def _build_compact_ui(self):
        bar = tk.Frame(self.outer, bg=BG_HEADER, padx=12, pady=7)
        bar.pack(fill="both", expand=True)
        self._bind_drag(bar)

        short_names = {"deepseek": "DS", "codex": "Codex", "gemini": "Gemini", "claude": "Claude"}
        for idx, st in enumerate(self.statuses):
            if idx > 0:
                sep = tk.Frame(bar, bg=BORDER_ROOT, width=1, height=14)
                sep.pack(side="left", padx=9)
                self._bind_drag(sep)

            dot_color = _state_color(st.state) if st.state in ("error", "warn") else PROVIDER_ACCENTS.get(st.key, COLOR_OK)
            dot = tk.Label(bar, text="●", fg=dot_color, bg=BG_HEADER, font=(FONT_FAMILY, 8))
            dot.pack(side="left")
            self._bind_drag(dot)

            lbl = tk.Label(
                bar,
                text=f" {short_names.get(st.key, st.name)} ",
                fg=TEXT_SECONDARY,
                bg=BG_HEADER,
                font=(FONT_FAMILY, 9),
            )
            lbl.pack(side="left")
            self._bind_drag(lbl)

            val = tk.Label(
                bar,
                text=st.compact_text,
                fg=_state_color(st.state) if st.state in ("error", "warn") else TEXT_PRIMARY,
                bg=BG_HEADER,
                font=("Consolas", 9, "bold"),
            )
            val.pack(side="left")
            self._bind_drag(val)

        # Compact control buttons
        btn_frame = tk.Frame(bar, bg=BG_HEADER)
        btn_frame.pack(side="right", padx=(12, 0))
        self._icon_btn(btn_frame, "↻", self.trigger_refresh, "立即刷新")
        self._icon_btn(btn_frame, "▢", self.toggle_compact, "展开完整卡片")
        self._icon_btn(btn_frame, "×", self.hide_window, "最小化到系统托盘")

    def _build_full_ui(self):
        # Header
        header = tk.Frame(self.outer, bg=BG_HEADER, padx=14, pady=9)
        header.pack(fill="x")
        self._bind_drag(header)

        title_wrap = tk.Frame(header, bg=BG_HEADER)
        title_wrap.pack(side="left")
        self._bind_drag(title_wrap)

        dot = tk.Label(title_wrap, text="◈", fg="#38BDF8", bg=BG_HEADER, font=(FONT_FAMILY, 11, "bold"))
        dot.pack(side="left")
        self._bind_drag(dot)

        title = tk.Label(title_wrap, text="AI 额度监控", fg=TEXT_PRIMARY, bg=BG_HEADER, font=(FONT_FAMILY, 10, "bold"))
        title.pack(side="left", padx=(6, 0))
        self._bind_drag(title)

        btns = tk.Frame(header, bg=BG_HEADER)
        btns.pack(side="right")

        pin_fg = "#38BDF8" if self.cfg.always_on_top else TEXT_MUTED
        self._icon_btn(btns, "📌", self.toggle_topmost, "置顶开关", fg=pin_fg)
        self._icon_btn(btns, "—", self.toggle_compact, "精简悬浮条")
        self._icon_btn(btns, "↻", self.trigger_refresh, "立即刷新")
        self._icon_btn(btns, "⚙", self.open_settings, "设置")
        self._icon_btn(btns, "×", self.hide_window, "最小化到系统托盘")

        # Cards container
        body = tk.Frame(self.outer, bg=BG_ROOT, padx=10, pady=8, width=320)
        body.pack(fill="both", expand=True)

        for st in self.statuses:
            self._build_provider_card(body, st)

        # Footer
        footer = tk.Frame(self.outer, bg=BG_ROOT, padx=12)
        footer.pack(fill="x", pady=(0, 8))
        self._bind_drag(footer)

        self.footer_left = tk.Label(footer, text="", fg=TEXT_MUTED, bg=BG_ROOT, font=(FONT_FAMILY, 8))
        self.footer_left.pack(side="left")
        self._bind_drag(self.footer_left)

        self.footer_right = tk.Label(footer, text="", fg=TEXT_MUTED, bg=BG_ROOT, font=(FONT_FAMILY, 8))
        self.footer_right.pack(side="right")
        self._bind_drag(self.footer_right)
        self._update_footer_text()

    def _build_provider_card(self, parent, st: ProviderStatus):
        accent = PROVIDER_ACCENTS.get(st.key, "#38BDF8")
        card = tk.Frame(
            parent,
            bg=BG_CARD,
            highlightbackground=BORDER_CARD,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        card.pack(fill="x", pady=(0, 8))
        self._bind_card_hover(card)

        # Top row: provider name + badge + headline
        top = tk.Frame(card, bg=BG_CARD)
        top.pack(fill="x")

        left = tk.Frame(top, bg=BG_CARD)
        left.pack(side="left")
        tk.Label(left, text="●", fg=accent, bg=BG_CARD, font=(FONT_FAMILY, 9)).pack(side="left")
        tk.Label(left, text=st.name, fg=TEXT_PRIMARY, bg=BG_CARD, font=(FONT_FAMILY, 10, "bold")).pack(side="left", padx=(5, 6))
        if st.badge:
            tk.Label(
                left,
                text=st.badge,
                fg=accent,
                bg=self._tint(accent),
                font=("Consolas", 8, "bold"),
                padx=7,
                pady=1,
            ).pack(side="left")

        headline_color = _state_color(st.state) if st.state in ("error", "warn") else TEXT_PRIMARY
        if st.key == "deepseek" and st.state == "ok":
            headline_color = "#38BDF8"
        tk.Label(
            top,
            text=st.headline,
            fg=headline_color,
            bg=BG_CARD,
            font=(FONT_FAMILY, 11, "bold"),
        ).pack(side="right")

        # Subtext
        if st.subtext:
            tk.Label(
                card,
                text=st.subtext,
                fg=TEXT_SECONDARY if st.state != "error" else "#FCA5A5",
                bg=BG_CARD,
                font=(FONT_FAMILY, 8),
                anchor="w",
                justify="left",
                wraplength=296,
            ).pack(fill="x", pady=(3, 0))

        # Quota bars
        for bar in st.bars:
            self._build_quota_bar(card, bar)

    def _build_quota_bar(self, parent, bar: QuotaBar):
        wrap = tk.Frame(parent, bg=BG_CARD)
        wrap.pack(fill="x", pady=(6, 0))

        meta = tk.Frame(wrap, bg=BG_CARD)
        meta.pack(fill="x", pady=(0, 3))
        tk.Label(
            meta,
            text=bar.label,
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            font=(FONT_FAMILY, 8),
        ).pack(side="left")
        tk.Label(
            meta,
            text=f"  {bar.remaining_pct:.0f}%",
            fg=_bar_color(bar.remaining_pct),
            bg=BG_CARD,
            font=("Consolas", 9, "bold"),
        ).pack(side="left")
        if bar.detail:
            tk.Label(
                meta,
                text=bar.detail,
                fg=TEXT_MUTED,
                bg=BG_CARD,
                font=(FONT_FAMILY, 8),
            ).pack(side="right")

        canvas = ProgressBarCanvas(wrap, bar.remaining_pct, height=7, width=290)
        canvas.pack(fill="x")

    def _icon_btn(self, parent, text: str, cmd, tooltip: str = "", fg: str = TEXT_SECONDARY):
        btn = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=BG_HEADER,
            fg=fg,
            activebackground=BG_BTN_HOVER,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            font=(FONT_FAMILY, 9),
            padx=7,
            pady=2,
            cursor="hand2",
        )
        btn.pack(side="left", padx=1)
        _hover_bg(btn, BG_HEADER, BG_BTN_HOVER)
        if tooltip:
            Tooltip(btn, tooltip)
        return btn

    @staticmethod
    def _tint(accent: str) -> str:
        base = [int(BG_CARD[i:i + 2], 16) for i in (1, 3, 5)]
        acc = [int(accent[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02X%02X%02X" % tuple(int(b + (a - b) * 0.16) for b, a in zip(base, acc))

    def _bind_card_hover(self, card):
        def _inside():
            try:
                px, py = card.winfo_pointerxy()
                x, y = card.winfo_rootx(), card.winfo_rooty()
                return x <= px < x + card.winfo_width() and y <= py < y + card.winfo_height()
            except tk.TclError:
                return False

        state = {"hover": False}

        def _enter(_e=None):
            if not state["hover"]:
                state["hover"] = True
                _recolor_tree(card, BG_CARD, BG_CARD_HOVER)

        def _leave(_e=None):
            def _check():
                if state["hover"] and not _inside():
                    state["hover"] = False
                    _recolor_tree(card, BG_CARD_HOVER, BG_CARD)
            card.after(20, _check)

        card.bind("<Enter>", _enter, add="+")
        card.bind("<Leave>", _leave, add="+")
        # Children bubble through the pointer check, so bind lazily once built
        card.after(100, lambda: self._bind_children_hover(card, _enter, _leave))

    def _bind_children_hover(self, widget, enter, leave):
        try:
            for child in widget.winfo_children():
                child.bind("<Enter>", enter, add="+")
                child.bind("<Leave>", leave, add="+")
                self._bind_children_hover(child, enter, leave)
        except tk.TclError:
            pass

    def _update_footer_text(self):
        if self.cfg.compact_mode or not hasattr(self, "footer_left"):
            return
        try:
            if self._refreshing:
                self.footer_left.config(text="正在刷新数据...")
            elif self._last_updated > 0:
                t_str = time.strftime("%H:%M:%S", time.localtime(self._last_updated))
                self.footer_left.config(text=f"更新于 {t_str}")
            else:
                self.footer_left.config(text="等待刷新")

            rem = max(0, int(self._next_refresh_at - time.time()))
            self.footer_right.config(text=f"{rem}s 后自动刷新" if rem > 0 else "即将刷新")
        except tk.TclError:
            pass

    def _tick(self):
        now = time.time()
        if not self._refreshing and self._next_refresh_at > 0 and now >= self._next_refresh_at:
            self.trigger_refresh()
        else:
            self._update_footer_text()
        self.root.after(1000, self._tick)

    def trigger_refresh(self):
        if self._refreshing:
            return
        self._refreshing = True
        self._update_footer_text()

        def _worker():
            f_ds = self._executor.submit(fetch_deepseek, self.cfg)
            f_cx = self._executor.submit(fetch_codex, self.cfg)
            f_ag = self._executor.submit(fetch_antigravity, self.cfg)
            gem, cla = f_ag.result()
            results = [f_ds.result(), f_cx.result(), gem, cla]
            self.root.after(0, lambda: self._on_refresh_done(results))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_refresh_done(self, results: List[ProviderStatus]):
        prev_by_key = {s.key: s for s in self.statuses}
        merged: List[ProviderStatus] = []
        for st in results:
            prev = prev_by_key.get(st.key)
            # On transient network/timeout error, keep last known good bars & headline
            is_transient = st.state == "error" and st.headline == "获取失败"
            if is_transient and prev and prev.state in ("ok", "warn"):
                base_sub = prev.subtext.split(" · 刷新超时")[0]
                prev.subtext = f"{base_sub} · 刷新超时，保留上次数据"
                merged.append(prev)
            else:
                merged.append(st)
        self.statuses = merged
        self._refreshing = False
        self._last_updated = time.time()
        self._next_refresh_at = self._last_updated + self.cfg.refresh_interval_sec
        self._build_layout()
        self._update_tray_tooltip()

    def _update_tray_tooltip(self):
        if not self._tray_icon:
            return
        parts = [f"{s.name}: {s.compact_text}" for s in self.statuses]
        self._tray_icon.title = "AI 额度监控\n" + "\n".join(parts)

    def toggle_compact(self):
        self.cfg.compact_mode = not self.cfg.compact_mode
        save_config(self.cfg)
        self._build_layout()

    def toggle_topmost(self):
        self.cfg.always_on_top = not self.cfg.always_on_top
        self.root.attributes("-topmost", self.cfg.always_on_top)
        save_config(self.cfg)
        self._build_layout()

    def open_settings(self):
        if self._settings_win and self._settings_win.winfo_exists():
            self._settings_win.lift()
            self._settings_win.focus_force()
            return
        self.show_window()

        def _after_save():
            self.root.attributes("-topmost", self.cfg.always_on_top)
            self.root.attributes("-alpha", self.cfg.opacity)
            if not self.cfg.edge_auto_hide and self._edge_tucked:
                self._untuck_from_edge(animate=True)
                self._docked_edge = None
            self.trigger_refresh()

        self._settings_win = SettingsDialog(self, self.cfg, on_save=_after_save)

    def _is_target_foreground(self) -> bool:
        pid, exe, title, cls_name = _get_foreground_app_info()
        if pid == self._own_pid:
            return True
        # Show on Windows Desktop (Progman / WorkerW)
        if exe == "explorer.exe" and cls_name in DESKTOP_WINDOW_CLASSES:
            return True
        if exe in FOREGROUND_TARGET_EXES:
            return True
        # Also match terminal windows actively titled with codex
        if exe in ("windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe") and "codex" in title:
            return True
        return False

    def _show_no_activate(self):
        self._visible = True
        self.root.deiconify()
        if sys.platform == "win32":
            try:
                hwnd = self.root.winfo_id()
                parent_hwnd = ctypes.windll.user32.GetParent(hwnd) or hwnd
                flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
                insert_after = HWND_TOPMOST if self.cfg.always_on_top else -2
                ctypes.windll.user32.SetWindowPos(parent_hwnd, insert_after, 0, 0, 0, 0, flags)
            except Exception:
                self.root.attributes("-topmost", self.cfg.always_on_top)
        else:
            self.root.attributes("-topmost", self.cfg.always_on_top)

    def _check_foreground(self):
        try:
            if self.cfg.auto_hide_by_foreground and not self._manual_hidden:
                if self._settings_win and self._settings_win.winfo_exists():
                    self._non_target_ticks = 0
                    if not self._visible:
                        self._show_no_activate()
                elif self._is_target_foreground():
                    self._non_target_ticks = 0
                    if not self._visible:
                        self._show_no_activate()
                else:
                    self._non_target_ticks += 1
                    # Brief 2-tick grace (~600ms) avoids flicker during Alt-Tab or menus
                    if self._non_target_ticks >= 2 and self._visible:
                        self._visible = False
                        self.root.withdraw()
        except Exception:
            pass
        self.root.after(300, self._check_foreground)

    def toggle_auto_hide(self):
        self.cfg.auto_hide_by_foreground = not self.cfg.auto_hide_by_foreground
        save_config(self.cfg)
        if not self.cfg.auto_hide_by_foreground and not self._manual_hidden and not self._visible:
            self.show_window()

    def toggle_edge_auto_hide(self):
        self.cfg.edge_auto_hide = not self.cfg.edge_auto_hide
        save_config(self.cfg)
        if not self.cfg.edge_auto_hide and self._edge_tucked:
            self._untuck_from_edge(animate=True)
            self._docked_edge = None

    def show_window(self):
        self._manual_hidden = False
        self._visible = True
        self.root.deiconify()
        if self._edge_tucked:
            self._untuck_from_edge(animate=False)
        self.root.attributes("-topmost", self.cfg.always_on_top)
        self.root.lift()

    def hide_window(self):
        self._manual_hidden = True
        self._visible = False
        self.root.withdraw()

    def toggle_window(self):
        if self._visible:
            self.hide_window()
        else:
            self.show_window()

    def check_github_update(self):
        def _worker():
            try:
                has_upd, local_sha, remote_sha, msg = check_for_update()
                self.root.after(0, lambda: self._on_update_checked(has_upd, local_sha, remote_sha, msg, None))
            except Exception as e:
                err = str(e)
                self.root.after(0, lambda: self._on_update_checked(False, "", "", "", err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_checked(self, has_upd: bool, local_sha: str, remote_sha: str, msg: str, err: Optional[str]):
        if err:
            messagebox.showwarning("检查更新失败", f"无法连接 GitHub：\n{err[:160]}", parent=self.root)
            return
        if not has_upd:
            messagebox.showinfo("已是最新版本", f"当前已是最新版本 ({remote_sha[:7]})：\n{msg}", parent=self.root)
            return
        ok = messagebox.askyesno(
            "发现新版本",
            f"检测到 GitHub 新版本：{remote_sha[:7]}\n更新内容：{msg}\n\n是否立即自动更新并重启？（不会覆盖你的本地 config.json）",
            parent=self.root,
        )
        if ok:
            app_dir = os.path.dirname(os.path.abspath(__file__))
            py = os.path.join(app_dir, ".venv", "Scripts", "pythonw.exe")
            if not os.path.isfile(py):
                py = sys.executable
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
            subprocess.Popen([py, os.path.join(app_dir, "update.py")], cwd=app_dir, creationflags=creationflags)

    def _start_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem("显示 / 隐藏悬浮窗", lambda: self.root.after(0, self.toggle_window), default=True),
            pystray.MenuItem(
                "仅在桌面 / AI 软件前台时显示",
                lambda: self.root.after(0, self.toggle_auto_hide),
                checked=lambda _item: self.cfg.auto_hide_by_foreground,
            ),
            pystray.MenuItem(
                "贴边自动隐藏（仿 QQ）",
                lambda: self.root.after(0, self.toggle_edge_auto_hide),
                checked=lambda _item: self.cfg.edge_auto_hide,
            ),
            pystray.MenuItem("切换精简悬浮条", lambda: self.root.after(0, self.toggle_compact)),
            pystray.MenuItem("立即刷新", lambda: self.root.after(0, self.trigger_refresh)),
            pystray.MenuItem("检查 GitHub 更新...", lambda: self.root.after(0, self.check_github_update)),
            pystray.MenuItem("设置 / 自动安装令牌...", lambda: self.root.after(0, self.open_settings)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda: self.root.after(0, self.quit_app)),
        )
        self._tray_icon = pystray.Icon("ai_quota_monitor", _create_tray_image(), "AI 额度监控", menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def quit_app(self):
        try:
            if self._tray_icon:
                self._tray_icon.stop()
        except Exception:
            pass
        try:
            self._executor.shutdown(wait=False)
        except Exception:
            pass
        self.root.quit()
        self.root.destroy()

    def run(self):
        self.root.mainloop()
