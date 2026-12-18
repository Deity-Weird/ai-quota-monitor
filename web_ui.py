"""Modern Windows 11 WebView2 floating desktop widget host.

Features:
- Native Windows 11 WebView2 HTML5/CSS3/SVG UI (web/index.html)
- Win11 native rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE)
- QQ-style screen edge auto-dock & smooth slide-out hide
- Foreground auto-show/hide (Windows Desktop, Antigravity, DSH, Codex/ChatGPT)
- HUD mouse click-through mode (WS_EX_TRANSPARENT)
- Global hotkeys: Alt+Q (show/hide), Alt+Shift+Q (compact), Alt+T (click-through)
- Low balance / low quota & quota reset Windows notifications
- System tray (pystray) + GitHub auto-update check
"""

import ctypes
from ctypes import wintypes
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

from PIL import Image
import pystray
import webview

from account_switcher import (
    delete_codex_slot,
    get_antigravity_account_info,
    launch_antigravity_switch_login,
    launch_codex_new_login,
    list_codex_accounts,
    save_current_codex_slot,
    switch_codex_slot,
)
from config import AppConfig, load_config, save_config
from hotkeys import (
    GlobalHotkeyManager,
    HK_TOGGLE_CLICKTHROUGH,
    HK_TOGGLE_COMPACT,
    HK_TOGGLE_SHOW,
)
from proc_utils import hidden_subprocess_kwargs, is_fullscreen_app_active
from providers import ProviderStatus, fetch_enabled
from setup_helper import (
    launch_antigravity_setup,
    launch_codex_setup,
    scan_local_credentials,
)
from setup_shortcuts import TRAY_PNG, render_modern_icon
from traffic_monitor import ProxyTrafficMonitor
from update import check_for_update

APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR / "web"

ALL_PROVIDER_META = [
    {"key": "deepseek", "name": "DeepSeek"},
    {"key": "codex", "name": "Codex (GPT)"},
    {"key": "gemini", "name": "Gemini (反重力)"},
    {"key": "claude", "name": "Claude (反重力)"},
    {"key": "openrouter", "name": "OpenRouter"},
    {"key": "siliconflow", "name": "硅基流动"},
    {"key": "oneapi", "name": "中转站 (OneAPI)"},
]

FOREGROUND_TARGET_EXES = {
    "antigravity.exe",
    "deepseek harness.exe",
    "dshweb.exe",
    "dsh.exe",
    "chatgpt.exe",
    "codex.exe",
}
DESKTOP_WINDOW_CLASSES = {"progman", "workerw", "shell_traywnd", "shell_secondarytraywnd"}
GA_ROOT = 2

# Win32 constants
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
LWA_ALPHA = 0x00000002

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080
SWP_FRAMECHANGED = 0x0020
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
WM_NCLBUTTONDOWN = 0x00A1
HTCAPTION = 2

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _get_screen_size() -> Tuple[int, int]:
    if sys.platform != "win32":
        return 1920, 1080
    user32 = ctypes.windll.user32
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def _get_monitor_work_area(hwnd: int) -> Tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of the monitor containing hwnd."""
    if sys.platform != "win32" or not hwnd:
        sw, sh = _get_screen_size()
        return 0, 0, sw, sh
    try:
        user32 = ctypes.windll.user32
        hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        pass
    sw, sh = _get_screen_size()
    return 0, 0, sw, sh


def _get_cursor_pos() -> Tuple[int, int]:
    pt = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _get_window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    rc = RECT()
    if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)
    return 0, 0, 360, 480


def _get_foreground_app_info() -> Tuple[int, int, str, str, str]:
    """Return (root_hwnd, pid, exe_basename_lower, window_title_lower, class_name_lower)."""
    if sys.platform != "win32":
        return 0, 0, "", "", ""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0, 0, "", "", ""
        root_hwnd = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(root_hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)

        title_buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(root_hwnd, title_buf, 256)
        title = title_buf.value.lower()

        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(root_hwnd, cls_buf, 128)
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
        return root_hwnd, pid_val, exe_name, title, cls_name
    except Exception:
        return 0, 0, "", "", ""


def _find_own_hwnd(title: str) -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.user32.FindWindowW(None, title) or 0)


def _apply_win11_rounded(hwnd: int, light: bool = True) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwm = ctypes.windll.dwmapi
        pref = ctypes.c_int(DWMWCP_ROUND)
        dwm.DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref))
        # Subtle border (light: #E2E8F0 -> BGR 0x00F0E8E2, dark: #242D42 -> BGR 0x00422D24)
        border = ctypes.c_uint(0x00F0E8E2 if light else 0x00422D24)
        dwm.DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border), ctypes.sizeof(border))
    except Exception:
        pass


def _apply_window_styles(hwnd: int, opacity: float, click_through: bool, topmost: bool) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    new_ex_style = (ex_style | WS_EX_LAYERED | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
    if click_through:
        new_ex_style |= WS_EX_TRANSPARENT
    else:
        new_ex_style &= ~WS_EX_TRANSPARENT

    # Windows taskbar only removes an already-visible window when it is hidden
    # before applying WS_EX_TOOLWINDOW & clearing WS_EX_APPWINDOW, then shown again.
    need_taskbar_refresh = ((ex_style & WS_EX_TOOLWINDOW) == 0) or ((ex_style & WS_EX_APPWINDOW) != 0)
    was_visible = bool(user32.IsWindowVisible(hwnd))
    if need_taskbar_refresh and was_visible:
        user32.ShowWindowAsync(hwnd, SW_HIDE)
        time.sleep(0.04)

    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_ex_style)

    eff_alpha = max(0.35, min(1.0, opacity * (0.78 if click_through else 1.0)))
    user32.SetLayeredWindowAttributes(hwnd, 0, int(eff_alpha * 255), LWA_ALPHA)

    insert_after = HWND_TOPMOST if topmost else HWND_NOTOPMOST
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED
    if need_taskbar_refresh and was_visible:
        user32.ShowWindowAsync(hwnd, SW_SHOWNOACTIVATE)
    user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags)


def _load_tray_image() -> Image.Image:
    if TRAY_PNG.is_file():
        try:
            return Image.open(TRAY_PNG).convert("RGBA")
        except Exception:
            pass
    return render_modern_icon(128).resize((64, 64), Image.Resampling.LANCZOS)


class QuotaWebApp:
    WINDOW_TITLE = "AI 额度监控"

    def __init__(self):
        self.cfg = load_config()
        self.statuses: List[ProviderStatus] = [
            ProviderStatus(key=k, name=k.title(), badge="...", headline="加载中...", compact_text="...")
            for k in self.cfg.enabled_providers
        ]
        self._refreshing = False
        self._last_updated = 0.0
        self._next_refresh_at = 0.0
        self._visible = True
        self._manual_hidden = False
        self._settings_open = False
        self._own_pid = os.getpid()
        self._hwnd: int = 0
        self._window: Optional[webview.Window] = None
        self._tray_icon: Optional[pystray.Icon] = None
        self._hotkeys: Optional[GlobalHotkeyManager] = None
        self._stop_event = threading.Event()

        # Edge docking state
        self._docked_edge: Optional[str] = None
        self._edge_tucked = False
        self._edge_outside_ticks = 0
        self._last_known_pos: Tuple[int, int] = (0, 0)
        self._moving_ticks = 0
        self._animating = False

        # Notification cooldown tracking
        self._alerted_low: Dict[str, float] = {}
        self._prev_pct: Dict[str, float] = {}

        # Proxy traffic monitor (Clash Party / Mihomo)
        self._traffic = ProxyTrafficMonitor(self.cfg.clash_controller_url, self.cfg.clash_controller_secret)
        self._traffic.configure(self.cfg.traffic_monitor_enabled, self.cfg.clash_controller_url, self.cfg.clash_controller_secret)

        # Cached Antigravity signed-in account info (avoid blocking get_state)
        self._agy_account: dict = {"installed": True, "signed_in": False, "email": "", "detail": "检测中..."}
        self._last_agy_acct_ts: float = 0.0
        self._stale_while_hidden: bool = False
        self._last_fullscreen_check: float = 0.0
        self._is_fullscreen: bool = False

    # ---------- Account Switcher Helpers ----------
    def _codex_auth_path(self) -> Path:
        return Path(self.cfg.codex_auth_path).expanduser()

    def _get_accounts_snapshot(self) -> dict:
        return {
            "codex": list_codex_accounts(self._codex_auth_path()),
            "antigravity": dict(self._agy_account),
        }

    def _refresh_agy_account_async(self) -> None:
        def _worker():
            self._agy_account = get_antigravity_account_info()
            self._last_agy_acct_ts = time.time()
            self._push_state()

        threading.Thread(target=_worker, daemon=True).start()

    # ---------- JS Bridge API ----------
    def get_state(self) -> dict:
        return {
            "config": asdict(self.cfg),
            "statuses": [asdict(s) for s in self.statuses],
            "all_providers": ALL_PROVIDER_META,
            "refreshing": self._refreshing,
            "last_updated": self._last_updated,
            "next_refresh_at": self._next_refresh_at,
            "click_through": self.cfg.click_through,
            "docked_edge": self._docked_edge,
            "traffic": self._traffic.get_summary(),
            "accounts": self._get_accounts_snapshot(),
        }

    def _push_state(self) -> None:
        if not self._window:
            return
        try:
            payload = json.dumps(self.get_state(), ensure_ascii=False)
            self._window.evaluate_js(f"window.onQuotaState && window.onQuotaState({payload})")
        except Exception:
            pass

    def refresh(self) -> dict:
        self.trigger_refresh()
        return {"ok": True}

    def toggle_compact(self) -> dict:
        self.cfg.compact_mode = not self.cfg.compact_mode
        save_config(self.cfg)
        self._push_state()
        return {"compact_mode": self.cfg.compact_mode}

    def toggle_theme(self) -> dict:
        self.cfg.theme = "dark" if self.cfg.theme == "light" else "light"
        save_config(self.cfg)
        _apply_win11_rounded(self._hwnd, light=(self.cfg.theme == "light"))
        self._push_state()
        return {"theme": self.cfg.theme}

    def toggle_topmost(self) -> dict:
        self.cfg.always_on_top = not self.cfg.always_on_top
        save_config(self.cfg)
        _apply_win11_rounded(self._hwnd, light=(self.cfg.theme == "light"))
        _apply_window_styles(self._hwnd, self.cfg.opacity, self.cfg.click_through, self.cfg.always_on_top)
        self._push_state()
        return {"always_on_top": self.cfg.always_on_top}

    def toggle_click_through(self) -> dict:
        self.cfg.click_through = not self.cfg.click_through
        save_config(self.cfg)
        _apply_win11_rounded(self._hwnd, light=(self.cfg.theme == "light"))
        _apply_window_styles(self._hwnd, self.cfg.opacity, self.cfg.click_through, self.cfg.always_on_top)
        self._push_state()
        if self._tray_icon:
            try:
                mode_msg = "已开启点击穿透（按 Alt+T 或托盘菜单关闭）" if self.cfg.click_through else "已恢复正常交互模式"
                self._tray_icon.notify(mode_msg, "AI 额度监控")
            except Exception:
                pass
        return {"click_through": self.cfg.click_through}

    def set_settings_open(self, is_open: bool) -> dict:
        self._settings_open = bool(is_open)
        if self._settings_open and self._edge_tucked:
            self._untuck_from_edge(animate=True)
        return {"ok": True}

    def hide_to_tray(self) -> dict:
        self.hide_window()
        return {"ok": True}

    def start_native_drag(self) -> dict:
        """Silky-smooth 120Hz Win32 drag loop using GetCursorPos + SetWindowPos (no JS IPC)."""
        if sys.platform != "win32" or not self._hwnd:
            return {"ok": False}
        if self._animating:
            return {"ok": False}

        def _drag_loop():
            user32 = ctypes.windll.user32
            self._animating = True
            self._edge_tucked = False
            self._edge_outside_ticks = 0
            sx, sy = _get_cursor_pos()
            wx, wy, ww, wh = _get_window_rect(self._hwnd)
            last_x, last_y = wx, wy

            try:
                while (user32.GetAsyncKeyState(0x01) & 0x8000) and not self._stop_event.is_set():
                    cx, cy = _get_cursor_pos()
                    nx = wx + (cx - sx)
                    ny = wy + (cy - sy)
                    if nx != last_x or ny != last_y:
                        user32.SetWindowPos(self._hwnd, 0, nx, ny, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)
                        last_x, last_y = nx, ny
                        self._last_known_pos = (nx, ny)
                    time.sleep(0.008)

                # Snap to monitor edge on release if within 28px
                ml, mt, mr, mb = _get_monitor_work_area(self._hwnd)
                fx = max(ml, min(mr - ww, last_x))
                fy = max(mt, min(mb - wh, last_y))
                snap_px = 28
                if self.cfg.edge_auto_hide:
                    if fx <= ml + snap_px:
                        self._docked_edge, fx = "left", ml
                    elif fx + ww >= mr - snap_px:
                        self._docked_edge, fx = "right", mr - ww
                    elif fy <= mt + snap_px:
                        self._docked_edge, fy = "top", mt
                    else:
                        self._docked_edge = None
                else:
                    self._docked_edge = None

                if (fx, fy) != (last_x, last_y):
                    user32.SetWindowPos(self._hwnd, 0, fx, fy, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)
                self._last_known_pos = (fx, fy)
                self._moving_ticks = 0
                self.cfg.window_x, self.cfg.window_y = fx, fy
                save_config(self.cfg)
            finally:
                self._animating = False

        threading.Thread(target=_drag_loop, daemon=True).start()
        return {"ok": True}

    def resize_to_content(self, width: int, height: int) -> dict:
        if not self._window or not self._hwnd:
            return {"ok": False}
        try:
            sw, sh = _get_screen_size()
            w = max(240, min(sw - 40, int(width)))
            h = max(36, min(sh - 60, int(height)))
            self._window.resize(w, h)
            if self._docked_edge and self.cfg.edge_auto_hide:
                _, _, ww, wh = _get_window_rect(self._hwnd)
                tx, ty = self._edge_coords(self._edge_tucked, ww, wh)
                ctypes.windll.user32.SetWindowPos(self._hwnd, 0, tx, ty, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)
                self._last_known_pos = (tx, ty)
        except Exception:
            pass
        return {"ok": True}

    def _refresh_dock_state_from_pos(self) -> None:
        if not self._hwnd or not self.cfg.edge_auto_hide:
            self._docked_edge = None
            return
        wx, wy, ww, _ = _get_window_rect(self._hwnd)
        ml, mt, mr, _ = _get_monitor_work_area(self._hwnd)
        snap_px = 28
        if wx <= ml + snap_px:
            self._docked_edge = "left"
        elif wx + ww >= mr - snap_px:
            self._docked_edge = "right"
        elif wy <= mt + snap_px:
            self._docked_edge = "top"
        else:
            self._docked_edge = None

    def reset_traffic_today(self) -> dict:
        self._traffic.reset_today()
        self._push_state()
        return {"ok": True}

    def toggle_traffic_monitor(self) -> dict:
        self.cfg.traffic_monitor_enabled = not self.cfg.traffic_monitor_enabled
        save_config(self.cfg)
        self._traffic.configure(self.cfg.traffic_monitor_enabled, self.cfg.clash_controller_url, self.cfg.clash_controller_secret)
        self._push_state()
        return {"traffic_monitor_enabled": self.cfg.traffic_monitor_enabled}

    def save_settings(self, patch: dict) -> dict:
        valid = set(AppConfig.__dataclass_fields__.keys())
        for k, v in (patch or {}).items():
            if k in valid:
                setattr(self.cfg, k, v)
        self.cfg.__post_init__()
        save_config(self.cfg)
        self._traffic.configure(self.cfg.traffic_monitor_enabled, self.cfg.clash_controller_url, self.cfg.clash_controller_secret)
        if not self.cfg.edge_auto_hide and self._edge_tucked:
            self._untuck_from_edge(animate=True)
            self._docked_edge = None
        elif self.cfg.edge_auto_hide:
            self._refresh_dock_state_from_pos()
        _apply_win11_rounded(self._hwnd, light=(self.cfg.theme == "light"))
        _apply_window_styles(self._hwnd, self.cfg.opacity, self.cfg.click_through, self.cfg.always_on_top)
        self.trigger_refresh()
        self._push_state()
        return {"ok": True}

    def scan_tokens(self) -> dict:
        res = scan_local_credentials()
        return asdict(res)

    def install_codex(self) -> dict:
        launch_codex_setup()
        return {"ok": True}

    def install_agy(self) -> dict:
        launch_antigravity_setup()
        return {"ok": True}

    def refresh_accounts(self) -> dict:
        self._agy_account = get_antigravity_account_info()
        self._last_agy_acct_ts = time.time()
        self._push_state()
        return {"ok": True, "accounts": self._get_accounts_snapshot()}

    def save_codex_account(self, label: str = "") -> dict:
        res = save_current_codex_slot(self._codex_auth_path(), label=label)
        self._push_state()
        return res

    def switch_codex_account(self, slot_id: str) -> dict:
        res = switch_codex_slot(self._codex_auth_path(), slot_id=slot_id)
        if res.get("ok"):
            if (self.cfg.codex_access_token or "").strip() or (self.cfg.codex_account_id or "").strip():
                self.cfg.codex_access_token = ""
                self.cfg.codex_account_id = ""
                save_config(self.cfg)
            self.trigger_refresh()
        self._push_state()
        return res

    def delete_codex_account(self, slot_id: str) -> dict:
        res = delete_codex_slot(self._codex_auth_path(), slot_id=slot_id)
        self._push_state()
        return res

    def login_new_codex_account(self) -> dict:
        res = launch_codex_new_login(self._codex_auth_path())
        self._push_state()
        return res

    def switch_antigravity_account(self) -> dict:
        return launch_antigravity_switch_login()

    def check_update(self) -> dict:
        try:
            has_upd, local_sha, remote_sha, msg = check_for_update()
            return {
                "has_update": has_upd,
                "local_sha": local_sha[:7] if local_sha else "",
                "remote_sha": remote_sha[:7] if remote_sha else "",
                "message": msg,
                "error": "",
            }
        except Exception as e:
            return {"has_update": False, "error": str(e)[:140]}

    def run_update(self) -> dict:
        py = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
        exe = str(py if py.is_file() else sys.executable)
        subprocess.Popen([exe, str(APP_DIR / "update.py")], cwd=str(APP_DIR), **hidden_subprocess_kwargs())
        return {"ok": True}

    # ---------- Refresh & Notifications ----------
    def trigger_refresh(self) -> None:
        if self._refreshing:
            return
        self._refreshing = True
        self._push_state()

        def _worker():
            try:
                results = fetch_enabled(self.cfg)
            except Exception:
                results = self.statuses
            now_t = time.time()
            if (now_t - self._last_agy_acct_ts >= 600.0) or not self._agy_account.get("email"):
                try:
                    self._agy_account = get_antigravity_account_info()
                    self._last_agy_acct_ts = time.time()
                except Exception:
                    pass
            prev_by_key = {s.key: s for s in self.statuses}
            merged: List[ProviderStatus] = []
            for st in results:
                prev = prev_by_key.get(st.key)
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
            self._check_notifications(merged)
            self._update_tray_tooltip()
            self._push_state()

        threading.Thread(target=_worker, daemon=True).start()

    def _check_notifications(self, statuses: List[ProviderStatus]) -> None:
        if not self.cfg.notify_enabled or not self._tray_icon or self._is_fullscreen:
            return
        now = time.time()
        cooldown = 1800  # 30 min per provider

        for st in statuses:
            if st.state not in ("ok", "warn", "error") or st.numeric_value is None:
                continue
            val = st.numeric_value
            if st.is_balance:
                thresh = self.cfg.notify_low_balance_cny if st.currency_symbol == "¥" else 1.0
                if val <= thresh and now - self._alerted_low.get(st.key, 0) > cooldown:
                    self._alerted_low[st.key] = now
                    try:
                        self._tray_icon.notify(f"{st.name} 余额偏低：当前仅剩 {st.headline}", "AI 余额预警")
                    except Exception:
                        pass
            else:
                prev_p = self._prev_pct.get(st.key)
                self._prev_pct[st.key] = val
                if val <= self.cfg.notify_low_quota_pct and now - self._alerted_low.get(st.key, 0) > cooldown:
                    self._alerted_low[st.key] = now
                    try:
                        self._tray_icon.notify(f"{st.name} 额度仅剩 {val:.0f}%", "AI 额度预警")
                    except Exception:
                        pass
                elif prev_p is not None and prev_p <= 30 and val >= 95:
                    try:
                        self._tray_icon.notify(f"{st.name} 额度已重置恢复至 {val:.0f}%", "AI 额度已恢复")
                    except Exception:
                        pass

    def _update_tray_tooltip(self) -> None:
        if not self._tray_icon:
            return
        parts = [f"{s.name}: {s.compact_text}" for s in self.statuses[:4]]
        self._tray_icon.title = "AI 额度监控\n" + "\n".join(parts)

    # ---------- Window Visibility & QQ-style Edge Dock ----------
    def show_window(self, activate: bool = True) -> None:
        self._manual_hidden = False
        self._visible = True
        if not self._hwnd:
            return
        user32 = ctypes.windll.user32
        # If explicitly activated (Alt+Q / tray), untuck and clamp inside monitor work area
        if activate:
            self._edge_tucked = False
            self._edge_outside_ticks = 0
            wx, wy, ww, wh = _get_window_rect(self._hwnd)
            ml, mt, mr, mb = _get_monitor_work_area(self._hwnd)
            cx = max(ml, min(mr - ww, wx))
            cy = max(mt, min(mb - wh, wy))
            if (cx, cy) != (wx, wy):
                user32.SetWindowPos(self._hwnd, 0, cx, cy, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)
                self._last_known_pos = (cx, cy)
        else:
            # When auto-showing on returning to Desktop/AI app, briefly untuck so user sees it immediately
            if self._edge_tucked and self._docked_edge:
                self._untuck_from_edge(animate=False)
                self._edge_outside_ticks = 0

        # ShowWindowAsync is safe to call from the background thread that doesn't own the HWND
        user32.ShowWindowAsync(self._hwnd, SW_SHOW if activate else SW_SHOWNOACTIVATE)
        insert_after = HWND_TOPMOST if self.cfg.always_on_top else HWND_NOTOPMOST
        flags = SWP_NOMOVE | SWP_NOSIZE | (0 if activate else SWP_NOACTIVATE) | SWP_SHOWWINDOW
        user32.SetWindowPos(self._hwnd, insert_after, 0, 0, 0, 0, flags)
        self._traffic.set_ui_active(True)
        if self._stale_while_hidden or (time.time() - self._last_updated >= self.cfg.refresh_interval_sec):
            self._stale_while_hidden = False
            self.trigger_refresh()

    def hide_window(self, manual: bool = True) -> None:
        if manual:
            self._manual_hidden = True
        self._visible = False
        self._traffic.set_ui_active(False)
        if self._hwnd:
            ctypes.windll.user32.ShowWindowAsync(self._hwnd, SW_HIDE)

    def toggle_window(self) -> None:
        if self._visible:
            self.hide_window(manual=True)
        else:
            self.show_window(activate=True)

    def _is_target_foreground(self) -> bool:
        root_hwnd, pid, exe, title, cls_name = _get_foreground_app_info()
        # Never hide when our own window (including WebView2 child process) is focused
        if (self._hwnd and root_hwnd == self._hwnd) or pid == self._own_pid:
            return True
        if exe == "explorer.exe" and cls_name in DESKTOP_WINDOW_CLASSES:
            return True
        if exe in FOREGROUND_TARGET_EXES:
            return True
        if exe in ("windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe") and "codex" in title:
            return True
        return False

    def _edge_coords(self, tucked: bool, ww: int, wh: int) -> Tuple[int, int]:
        ml, mt, mr, mb = _get_monitor_work_area(self._hwnd)
        peek = 16
        cur_x = self.cfg.window_x if self.cfg.window_x >= ml else mr - ww - 24
        cur_y = self.cfg.window_y if self.cfg.window_y >= mt else mt + 48
        base_x = max(ml, min(mr - ww, cur_x))
        base_y = max(mt, min(mb - wh, cur_y))
        if self._docked_edge == "right":
            return (mr - peek if tucked else mr - ww), base_y
        if self._docked_edge == "left":
            return (ml - ww + peek if tucked else ml), base_y
        if self._docked_edge == "top":
            return base_x, (mt - wh + peek if tucked else mt)
        return base_x, base_y

    def _animate_to(self, tx: int, ty: int, steps: int = 7) -> None:
        if not self._hwnd:
            return
        self._animating = True
        sx, sy, _, _ = _get_window_rect(self._hwnd)
        for i in range(1, steps + 1):
            if self._stop_event.is_set():
                break
            t = i / float(steps)
            ease = 1.0 - (1.0 - t) ** 3
            cx = int(round(sx + (tx - sx) * ease))
            cy = int(round(sy + (ty - sy) * ease))
            ctypes.windll.user32.SetWindowPos(self._hwnd, 0, cx, cy, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)
            self._last_known_pos = (cx, cy)
            time.sleep(0.015)
        self._last_known_pos = (tx, ty)
        self._animating = False

    def _tuck_to_edge(self, animate: bool = True) -> None:
        if not self._docked_edge or self._edge_tucked or not self._hwnd:
            return
        self._edge_tucked = True
        _, _, ww, wh = _get_window_rect(self._hwnd)
        tx, ty = self._edge_coords(True, ww, wh)
        if animate:
            threading.Thread(target=self._animate_to, args=(tx, ty), daemon=True).start()
        else:
            ctypes.windll.user32.SetWindowPos(self._hwnd, 0, tx, ty, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)

    def _untuck_from_edge(self, animate: bool = True) -> None:
        if not self._docked_edge or not self._edge_tucked or not self._hwnd:
            return
        self._edge_tucked = False
        _, _, ww, wh = _get_window_rect(self._hwnd)
        tx, ty = self._edge_coords(False, ww, wh)
        if animate:
            threading.Thread(target=self._animate_to, args=(tx, ty), daemon=True).start()
        else:
            ctypes.windll.user32.SetWindowPos(self._hwnd, 0, tx, ty, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)

    def _background_loop(self) -> None:
        non_target_ticks = 0
        last_fg_check = 0.0
        last_traffic_push = 0.0
        while not self._stop_event.is_set():
            now = time.time()

            # 0. Check fullscreen exclusive app state (~1s) to avoid background subprocesses & popups
            if now - self._last_fullscreen_check >= 1.0:
                self._last_fullscreen_check = now
                self._is_fullscreen = is_fullscreen_app_active()
            self._traffic.set_ui_active(self._visible and not self._is_fullscreen)

            # 1. Auto-refresh timer (paused when hidden or fullscreen; resumes immediately on show)
            if not self._refreshing and self._next_refresh_at > 0 and now >= self._next_refresh_at:
                if self._visible and not self._is_fullscreen:
                    self._stale_while_hidden = False
                    self.trigger_refresh()
                else:
                    self._stale_while_hidden = True

            # 1b. Live push proxy traffic updates every 4s when visible, non-fullscreen & enabled
            if self.cfg.traffic_monitor_enabled and self._visible and not self._is_fullscreen and not self._settings_open and now - last_traffic_push >= 4.0:
                last_traffic_push = now
                self._push_state()

            if self._hwnd:
                # 2. Foreground auto-show/hide (~300ms)
                if now - last_fg_check >= 0.3:
                    last_fg_check = now
                    if self.cfg.auto_hide_by_foreground and not self._manual_hidden:
                        if self._is_fullscreen and not self._settings_open:
                            non_target_ticks += 1
                            if self._visible:
                                self.hide_window(manual=False)
                        elif self._settings_open or self._is_target_foreground():
                            non_target_ticks = 0
                            if not self._visible:
                                self.show_window(activate=False)
                        else:
                            non_target_ticks += 1
                            # 4 ticks (~1.2s) prevents disappearing on brief menus/popups
                            if non_target_ticks >= 4 and self._visible:
                                self.hide_window(manual=False)

                # 3. Track user drag end & QQ-style edge dock (~90ms)
                if self._visible and not self._animating:
                    wx, wy, ww, wh = _get_window_rect(self._hwnd)
                    lbtn_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)

                    if (wx, wy) != self._last_known_pos:
                        # Window moved by user drag (even if mouse button already released before this tick)
                        self._last_known_pos = (wx, wy)
                        self._moving_ticks = 1
                        self._edge_tucked = False
                        self._edge_outside_ticks = 0
                    elif self._moving_ticks > 0 and not lbtn_down:
                        # Drag just settled -> snap to monitor edge if within 28px
                        self._moving_ticks = 0
                        ml, mt, mr, mb = _get_monitor_work_area(self._hwnd)
                        cx = max(ml, min(mr - ww, wx))
                        cy = max(mt, min(mb - wh, wy))
                        snap_px = 28
                        if self.cfg.edge_auto_hide:
                            if cx <= ml + snap_px:
                                self._docked_edge, cx = "left", ml
                            elif cx + ww >= mr - snap_px:
                                self._docked_edge, cx = "right", mr - ww
                            elif cy <= mt + snap_px:
                                self._docked_edge, cy = "top", mt
                            else:
                                self._docked_edge = None
                        else:
                            self._docked_edge = None
                        if (cx, cy) != (wx, wy):
                            ctypes.windll.user32.SetWindowPos(self._hwnd, 0, cx, cy, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004)
                        self._last_known_pos = (cx, cy)
                        self.cfg.window_x, self.cfg.window_y = cx, cy
                        save_config(self.cfg)

                    # Edge hover tuck / untuck
                    if self.cfg.edge_auto_hide and self._docked_edge and not self._settings_open and not lbtn_down and self._moving_ticks == 0:
                        px, py = _get_cursor_pos()
                        margin = 10
                        inside = (wx - margin <= px <= wx + ww + margin) and (wy - margin <= py <= wy + wh + margin)
                        if inside:
                            self._edge_outside_ticks = 0
                            if self._edge_tucked:
                                self._untuck_from_edge(animate=True)
                        else:
                            self._edge_outside_ticks += 1
                            if self._edge_outside_ticks >= 5 and not self._edge_tucked:
                                self._tuck_to_edge(animate=True)

            time.sleep(0.09)

    # ---------- Tray & Hotkeys ----------
    def _toggle_fg_auto_hide(self) -> None:
        self.cfg.auto_hide_by_foreground = not self.cfg.auto_hide_by_foreground
        save_config(self.cfg)
        if not self.cfg.auto_hide_by_foreground and not self._manual_hidden and not self._visible:
            self.show_window(activate=False)
        self._push_state()

    def _toggle_edge_auto_hide(self) -> None:
        self.cfg.edge_auto_hide = not self.cfg.edge_auto_hide
        save_config(self.cfg)
        if not self.cfg.edge_auto_hide and self._edge_tucked:
            self._untuck_from_edge(animate=True)
            self._docked_edge = None
        elif self.cfg.edge_auto_hide:
            self._refresh_dock_state_from_pos()
        self._push_state()

    def _open_settings_from_tray(self, tab: str = "tokens") -> None:
        self.show_window(activate=True)
        if self._window:
            try:
                tab_arg = json.dumps(tab)
                self._window.evaluate_js(f"window.openSettingsModal && window.openSettingsModal({tab_arg})")
            except Exception:
                pass

    def _start_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("显示 / 隐藏悬浮窗 (Alt+Q)", lambda: self.toggle_window(), default=True),
            pystray.MenuItem("切换精简悬浮条 (Alt+Shift+Q)", lambda: self.toggle_compact()),
            pystray.MenuItem(
                "仅在桌面 / AI 软件前台时显示",
                lambda: self._toggle_fg_auto_hide(),
                checked=lambda _i: self.cfg.auto_hide_by_foreground,
            ),
            pystray.MenuItem(
                "贴边自动隐藏（仿 QQ）",
                lambda: self._toggle_edge_auto_hide(),
                checked=lambda _i: self.cfg.edge_auto_hide,
            ),
            pystray.MenuItem(
                "HUD 鼠标点击穿透 (Alt+T)",
                lambda: self.toggle_click_through(),
                checked=lambda _i: self.cfg.click_through,
            ),
            pystray.MenuItem(
                "代理流量监控 (Clash Party)",
                lambda: self.toggle_traffic_monitor(),
                checked=lambda _i: self.cfg.traffic_monitor_enabled,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("立即刷新", lambda: self.trigger_refresh()),
            pystray.MenuItem("快速切换账号...", lambda: self._open_settings_from_tray("accounts")),
            pystray.MenuItem("设置 / 令牌与更新...", lambda: self._open_settings_from_tray("tokens")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda: self.quit_app()),
        )
        self._tray_icon = pystray.Icon("ai_quota_monitor", _load_tray_image(), self.WINDOW_TITLE, menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def _on_window_loaded(self) -> None:
        # Locate HWND and apply native Win11 rounded corners + layered styles
        for _ in range(25):
            hwnd = _find_own_hwnd(self.WINDOW_TITLE)
            if hwnd:
                self._hwnd = hwnd
                break
            time.sleep(0.08)

        if self._hwnd:
            _apply_win11_rounded(self._hwnd, light=(self.cfg.theme == "light"))
            _apply_window_styles(self._hwnd, self.cfg.opacity, self.cfg.click_through, self.cfg.always_on_top)
            wx, wy, ww, _ = _get_window_rect(self._hwnd)
            ml, mt, mr, _ = _get_monitor_work_area(self._hwnd)
            self._last_known_pos = (wx, wy)
            if self.cfg.edge_auto_hide:
                if wx <= ml + 12:
                    self._docked_edge = "left"
                elif wx + ww >= mr - 12:
                    self._docked_edge = "right"
                elif wy <= mt + 12:
                    self._docked_edge = "top"

        self._push_state()
        self._refresh_agy_account_async()
        self.trigger_refresh()
        threading.Thread(target=self._background_loop, daemon=True).start()

    def quit_app(self) -> None:
        self._stop_event.set()
        try:
            self._traffic.stop()
        except Exception:
            pass
        if self._hotkeys:
            self._hotkeys.stop()
        if self._tray_icon:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        if self._window:
            try:
                self._window.destroy()
            except Exception:
                pass

    def run(self) -> None:
        sw, sh = _get_screen_size()
        init_w = 348
        init_h = 540
        if 0 <= self.cfg.window_x <= sw - 60 and 0 <= self.cfg.window_y <= sh - 50:
            x, y = self.cfg.window_x, self.cfg.window_y
        else:
            x, y = sw - init_w - 24, 48

        self._start_tray()
        self._hotkeys = GlobalHotkeyManager({
            HK_TOGGLE_SHOW: self.toggle_window,
            HK_TOGGLE_COMPACT: self.toggle_compact,
            HK_TOGGLE_CLICKTHROUGH: self.toggle_click_through,
        })
        self._hotkeys.start()

        index_html = str((WEB_DIR / "index.html").resolve())
        self._window = webview.create_window(
            title=self.WINDOW_TITLE,
            url=index_html,
            js_api=self,
            width=init_w,
            height=init_h,
            min_size=(200, 36),
            x=x,
            y=y,
            frameless=True,
            easy_drag=False,
            on_top=self.cfg.always_on_top,
            resizable=False,
            background_color="#FFFFFF" if self.cfg.theme == "light" else "#090C14",
        )
        webview.start(func=self._on_window_loaded, gui="edgechromium", debug=False)
