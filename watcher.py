"""Lightweight Windows background watcher.

Automatically launches AI 额度监控 whenever DeepSeek Harness (DSH),
Antigravity (反重力), ChatGPT, or Codex is opened.
Uses Win32 CreateToolhelp32Snapshot directly (no subprocesses, <0.05% CPU).
"""

import ctypes
from ctypes import wintypes
import subprocess
import sys
import time
from pathlib import Path
from typing import Set

from proc_utils import hidden_subprocess_kwargs, is_fullscreen_app_active

APP_DIR = Path(__file__).resolve().parent
PYTHONW = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
MAIN_SCRIPT = APP_DIR / "main.py"

WATCHER_MUTEX = "Local\\AIQuotaMonitor_Watcher_v1"
APP_MUTEX = "Local\\AIQuotaMonitor_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183

# Lowercase executable names to trigger auto-launch
TARGET_EXECUTABLES = {
    "deepseek harness.exe",  # DSH
    "dshweb.exe",            # DSH Web
    "dsh.exe",
    "antigravity.exe",       # 反重力
    "chatgpt.exe",           # ChatGPT
    "codex.exe",             # Codex
}

POLL_INTERVAL_SEC = 4.0

# Win32 Toolhelp32 structures
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
SYNCHRONIZE = 0x00100000


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _get_running_exes() -> Set[str]:
    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return set()
    exes: Set[str] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                exes.add(entry.szExeFile.lower())
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return exes


def _is_app_running() -> bool:
    kernel32 = ctypes.windll.kernel32
    h = kernel32.OpenMutexW(SYNCHRONIZE, False, APP_MUTEX)
    if h:
        kernel32.CloseHandle(h)
        return True
    return False


def _launch_app() -> None:
    if _is_app_running() or is_fullscreen_app_active():
        return
    exe = str(PYTHONW if PYTHONW.is_file() else sys.executable)
    subprocess.Popen(
        [exe, str(MAIN_SCRIPT)],
        cwd=str(APP_DIR),
        close_fds=True,
        **hidden_subprocess_kwargs(),
    )


def main():
    if sys.platform != "win32":
        return

    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, WATCHER_MUTEX)
    if mutex and kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)
        return

    try:
        prev_active: Set[str] = set()
        while True:
            running = _get_running_exes()
            active_targets = running & TARGET_EXECUTABLES
            newly_opened = active_targets - prev_active
            if newly_opened:
                _launch_app()
            prev_active = active_targets
            time.sleep(POLL_INTERVAL_SEC)
    finally:
        if mutex:
            kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    main()
