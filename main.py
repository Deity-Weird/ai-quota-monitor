import ctypes
import sys

MUTEX_NAME = "Local\\AIQuotaMonitor_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183


def _enable_windows_dpi_awareness():
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _acquire_single_instance_mutex():
    if sys.platform != "win32":
        return object()
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if handle and kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def main():
    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        return
    _enable_windows_dpi_awareness()
    try:
        try:
            from web_ui import QuotaWebApp
            app = QuotaWebApp()
        except Exception:
            # Graceful fallback to classic tkinter UI if WebView2 is unavailable
            from ui import QuotaMonitorApp
            app = QuotaMonitorApp()
        app.run()
    finally:
        if sys.platform == "win32" and mutex:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex)
            except Exception:
                pass


if __name__ == "__main__":
    main()
