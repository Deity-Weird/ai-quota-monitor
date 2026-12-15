"""Pure Win32 global hotkeys (zero extra dependencies).

Hotkeys:
  - Alt + Q         : Toggle show/hide floating window
  - Alt + Shift + Q : Toggle compact floating pill mode
  - Alt + T         : Toggle HUD mouse click-through mode
"""

import ctypes
from ctypes import wintypes
import sys
import threading
from typing import Callable, Dict

MOD_ALT = 0x0001
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

VK_Q = 0x51
VK_T = 0x54

HK_TOGGLE_SHOW = 1
HK_TOGGLE_COMPACT = 2
HK_TOGGLE_CLICKTHROUGH = 3


class GlobalHotkeyManager:
    def __init__(self, callbacks: Dict[int, Callable[[], None]]):
        self._callbacks = callbacks
        self._thread: threading.Thread = None
        self._thread_id: int = 0

    def start(self) -> None:
        if sys.platform != "win32":
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        user32.RegisterHotKey(None, HK_TOGGLE_SHOW, MOD_ALT | MOD_NOREPEAT, VK_Q)
        user32.RegisterHotKey(None, HK_TOGGLE_COMPACT, MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_Q)
        user32.RegisterHotKey(None, HK_TOGGLE_CLICKTHROUGH, MOD_ALT | MOD_NOREPEAT, VK_T)

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    cb = self._callbacks.get(int(msg.wParam))
                    if cb:
                        try:
                            cb()
                        except Exception:
                            pass
        finally:
            for hk_id in (HK_TOGGLE_SHOW, HK_TOGGLE_COMPACT, HK_TOGGLE_CLICKTHROUGH):
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass

    def stop(self) -> None:
        if sys.platform != "win32" or not self._thread_id:
            return
        try:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass
