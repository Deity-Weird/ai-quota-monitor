"""Windows process hiding and fullscreen-detection helpers."""

import ctypes
import subprocess
import sys


def hidden_subprocess_kwargs() -> dict:
    """Return subprocess keyword args to suppress Windows console window flashes."""
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": si,
    }


def is_fullscreen_app_active() -> bool:
    """Return True if a fullscreen exclusive/D3D/presentation app is active."""
    if sys.platform != "win32":
        return False
    try:
        state = ctypes.c_int(0)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        # QUNS_BUSY=2, QUNS_RUNNING_D3D_FULL_SCREEN=3, QUNS_PRESENTATION_MODE=4
        return hr == 0 and state.value in (2, 3, 4)
    except Exception:
        return False
