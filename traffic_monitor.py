"""Per-software proxy traffic monitor for Clash Party / Mihomo.

Reads live connections from Clash Party's Mihomo Controller (auto-discovers
Windows Named Pipe \\.\pipe\MihomoParty\mihomo-* or uses custom HTTP controller).
Only counts PROXIED traffic (excludes DIRECT / REJECT), resolves exact software
names via Mihomo metadata + Win32 GetExtendedTcpTable (sourcePort -> PID -> exe),
and calculates both actual bytes and node-multiplier-adjusted billed bytes (e.g. 3x).
"""

import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

from proc_utils import hidden_subprocess_kwargs

APP_DIR = Path(__file__).resolve().parent
TRAFFIC_FILE = APP_DIR / "traffic_history.json"

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
AF_INET = 2
TCP_TABLE_OWNER_PID_ALL = 5

# Normalize raw executable names into clean human-readable software names
SOFTWARE_ALIASES = {
    "antigravity.exe": "反重力 (Antigravity)",
    "agy.exe": "反重力 (Antigravity)",
    "agy-desktop-helper.exe": "反重力 (Antigravity)",
    "language_server.exe": "反重力 (Antigravity)",
    "language_server_windows_x64.exe": "反重力 (Antigravity)",
    "codex.exe": "Codex",
    "chatgpt.exe": "Codex",
    "codex-computer-use-swift.exe": "Codex",
    "deepseek harness.exe": "DSH (DeepSeek)",
    "dshweb.exe": "DSH (DeepSeek)",
    "dsh.exe": "DSH (DeepSeek)",
    "git.exe": "Git",
    "git-remote-https.exe": "Git",
    "git-remote-http.exe": "Git",
    "ssh.exe": "Git / SSH",
    "msedge.exe": "Edge 浏览器",
    "chrome.exe": "Chrome 浏览器",
    "firefox.exe": "Firefox 浏览器",
    "code.exe": "VS Code",
    "cursor.exe": "Cursor",
    "python.exe": "Python",
    "pythonw.exe": "Python",
    "node.exe": "Node.js",
    "curl.exe": "curl",
    "powershell.exe": "PowerShell",
    "pwsh.exe": "PowerShell",
    "steam.exe": "Steam",
    "steamwebhelper.exe": "Steam",
    "discord.exe": "Discord",
    "telegram.exe": "Telegram",
    "clash party.exe": "Clash Party",
    "mihomo.exe": "Clash Party",
}

MULTIPLIER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[xX×]|倍)")


def format_bytes(num_bytes: float) -> str:
    n = max(0.0, float(num_bytes))
    if n >= 1024 ** 3:
        return f"{n / (1024 ** 3):.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / (1024 ** 2):.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{int(n)} B"


def _parse_multiplier(chains: List[str]) -> float:
    if not chains:
        return 1.0
    # chains[0] is typically the outbound proxy node name (e.g. "🇸🇬 新加坡 I3 | 3x")
    for node in chains[:2]:
        m = MULTIPLIER_RE.search(str(node or ""))
        if m:
            try:
                val = float(m.group(1))
                if 0.01 <= val <= 50.0:
                    return val
            except Exception:
                pass
    return 1.0


def _is_proxied_chain(chains: List[str]) -> bool:
    if not chains:
        return False
    first = str(chains[0] or "").strip().upper()
    if first in ("DIRECT", "REJECT", "REJECT-DROP", "PASS"):
        return False
    if "直连" in first or "REJECT" in first:
        return False
    return True


def _pid_to_exe(pid: int, cache: Dict[int, str]) -> str:
    if pid in cache:
        return cache[pid]
    if sys.platform != "win32" or pid <= 4:
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not hproc:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                name = os.path.basename(buf.value)
                cache[pid] = name
                return name
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def _build_local_tcp_port_pid_map() -> Dict[int, int]:
    """Map local TCP source port -> owning PID using Win32 GetExtendedTcpTable."""
    if sys.platform != "win32":
        return {}
    mapping: Dict[int, int] = {}
    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = wintypes.DWORD(0)
        iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
        if size.value <= 0:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
        if ret != 0:
            return {}
        raw = buf.raw
        num_entries = struct.unpack_from("<I", raw, 0)[0]
        # MIB_TCPROW_OWNER_PID is 24 bytes: state, localAddr, localPort, remoteAddr, remotePort, owningPid
        offset = 4
        for _ in range(num_entries):
            if offset + 24 > len(raw):
                break
            _, _, local_port_raw, _, _, pid = struct.unpack_from("<IIIIII", raw, offset)
            local_port = socket.ntohs(local_port_raw & 0xFFFF)
            if local_port and pid > 4:
                mapping[local_port] = pid
            offset += 24
    except Exception:
        pass
    return mapping


def _normalize_software(proc_name: str, host: str) -> str:
    clean = os.path.basename((proc_name or "").strip())
    low = clean.lower()
    if low in SOFTWARE_ALIASES:
        return SOFTWARE_ALIASES[low]
    if clean and clean not in (":System", "System", "Unknown", "unknown"):
        # Strip .exe for cleaner display
        return clean[:-4] if low.endswith(".exe") else clean

    # Fallback attribution by destination host when Clash Party records process as Unknown/empty
    h = (host or "").lower()
    if any(k in h for k in ("cloudcode-pa.googleapis.com", "aicode.googleapis.com", "antigravity.google", "generativelanguage.googleapis.com")):
        return "反重力 (Antigravity)"
    if any(k in h for k in ("storage.googleapis.com", "play.googleapis.com", "googleapis.com")):
        return "Google / 反重力组件"
    if any(k in h for k in ("chatgpt.com", "openai.com", "oaistatic.com", "oaiusercontent.com")):
        return "Codex"
    if any(k in h for k in ("github.com", "githubusercontent.com", "githubassets.com")):
        return "Git / GitHub"
    if "deepseek.com" in h:
        return "DSH (DeepSeek)"
    if h:
        parts = h.split(".")
        domain = ".".join(parts[-2:]) if len(parts) >= 2 else h
        return f"其他 ({domain})"
    return "未知进程"


def _query_clash_party_db_today() -> Optional[List[dict]]:
    """Read today's exact per-(outbound, process, host) traffic from Clash Party's traffic-usage.db.

    Uses Node.js v22+ built-in node:sqlite (read-only) because Python 3.9's older sqlite3
    cannot parse SQLite STRICT tables. Returns None if DB or node:sqlite is unavailable.
    """
    if sys.platform != "win32":
        return None
    appdata = os.environ.get("APPDATA", "")
    db_path = Path(appdata) / "mihomo-party" / "traffic-usage.db"
    if not db_path.is_file():
        return None
    node_exe = shutil.which("node")
    if not node_exe:
        return None

    now = datetime.now()
    today_start_ms = int(datetime(now.year, now.month, now.day).timestamp() * 1000)
    sql = (
        "SELECT outbound, process, host, SUM(upload) AS up, SUM(download) AS down "
        "FROM traffic_usage WHERE resolution = 300000 AND bucket >= ? "
        "GROUP BY outbound, process, host"
    )
    js = (
        "const { DatabaseSync } = require('node:sqlite');"
        "const db = new DatabaseSync(process.argv[1], { readOnly: true });"
        f"const rows = db.prepare({json.dumps(sql)}).all(Number(process.argv[2]));"
        "process.stdout.write(JSON.stringify(rows));"
    )
    try:
        p = subprocess.run(
            [node_exe, "-e", js, str(db_path), str(today_start_ms)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            **hidden_subprocess_kwargs(),
        )
        if p.returncode == 0 and p.stdout.strip().startswith("["):
            return json.loads(p.stdout)
    except Exception:
        pass
    return None


def _find_mihomo_pipe() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        for name in os.listdir(r"\\.\pipe\\"):
            low = name.lower()
            if "mihomo" in low or "clash" in low:
                return r"\\.\pipe\\" + name
    except Exception:
        pass
    return None


def _fetch_connections_pipe(pipe_path: str) -> dict:
    with open(pipe_path, "r+b", buffering=0) as f:
        f.write(b"GET /connections HTTP/1.0\r\nHost: localhost\r\n\r\n")
        chunks = []
        while True:
            b = f.read(65536)
            if not b:
                break
            chunks.append(b)
    raw = b"".join(chunks)
    body = raw.split(b"\r\n\r\n", 1)[-1].decode("utf-8", errors="replace")
    return json.loads(body)


def _fetch_connections_http(base_url: str, secret: str = "") -> dict:
    import requests
    url = base_url.rstrip("/") + "/connections"
    headers = {}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    r = requests.get(url, headers=headers, timeout=5)
    r.raise_for_status()
    return r.json()


class ProxyTrafficMonitor:
    def __init__(self, controller_url: str = "", controller_secret: str = ""):
        self.controller_url = (controller_url or "").strip()
        self.controller_secret = (controller_secret or "").strip()
        self._lock = threading.Lock()
        self._enabled = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._connected = False
        self._source_label = "未连接"
        self._last_error = ""
        self._conn_prev: Dict[str, Tuple[int, int]] = {}  # conn_id -> (up, down)
        self._pid_cache: Dict[int, str] = {}
        self._last_save_ts = 0.0
        self._last_db_ts = 0.0
        self._db_summary_apps: Optional[Dict[str, dict]] = None
        self._db_direct_bytes: int = 0
        self._db_reset_offset: Dict[str, dict] = {}
        self._last_sample_ts = 0.0
        self._up_speed = 0.0
        self._down_speed = 0.0
        self._ui_active = True

        self._data = self._load_data()

    def _load_data(self) -> dict:
        if TRAFFIC_FILE.is_file():
            try:
                d = json.loads(TRAFFIC_FILE.read_text(encoding="utf-8"))
                if isinstance(d, dict) and isinstance(d.get("days"), dict):
                    return d
            except Exception:
                pass
        return {"days": {}}

    def _save_data(self) -> None:
        try:
            # Keep last 7 days only
            days = self._data.get("days") or {}
            if len(days) > 7:
                for old_k in sorted(days.keys())[:-7]:
                    days.pop(old_k, None)
            TRAFFIC_FILE.write_text(json.dumps(self._data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def configure(self, enabled: bool, controller_url: str = "", controller_secret: str = "") -> None:
        with self._lock:
            self.controller_url = (controller_url or "").strip()
            self.controller_secret = (controller_secret or "").strip()
            self._enabled = bool(enabled)
        if enabled and (self._thread is None or not self._thread.is_alive()):
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def set_ui_active(self, active: bool) -> None:
        self._ui_active = bool(active)

    def reset_today(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self._data.setdefault("days", {})[today] = {}
            if self._db_summary_apps is not None:
                # Snapshot current DB totals as reset baseline
                self._db_reset_offset = {
                    k: {"actual": v["actual"], "billed": v["billed"], "up": v["up"], "down": v["down"]}
                    for k, v in self._db_summary_apps.items()
                }
            self._save_data()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._save_data()

    def _refresh_from_clash_db(self) -> bool:
        rows = _query_clash_party_db_today()
        if rows is None:
            return False
        apps: Dict[str, dict] = {}
        direct_total = 0
        for r in rows:
            outbound = str(r.get("outbound") or "").strip()
            up = int(r.get("up") or 0)
            down = int(r.get("down") or 0)
            total = up + down
            if total <= 0:
                continue
            if not _is_proxied_chain([outbound]):
                direct_total += total
                continue
            proc = str(r.get("process") or "").strip()
            host = str(r.get("host") or "").strip()
            app_name = _normalize_software(proc, host)
            mult = _parse_multiplier([outbound])
            billed = total * mult
            rec = apps.setdefault(app_name, {"up": 0, "down": 0, "actual": 0, "billed": 0.0, "last_node": outbound, "mult": mult})
            rec["up"] += up
            rec["down"] += down
            rec["actual"] += total
            rec["billed"] += billed
            if mult > rec["mult"]:
                rec["mult"] = mult
                rec["last_node"] = outbound

        with self._lock:
            self._db_summary_apps = apps
            self._db_direct_bytes = direct_total
            self._connected = True
            self._source_label = "Clash Party (今日完整)"
            self._last_error = ""
        return True

    def _poll_once(self) -> None:
        now = time.time()
        # Only spawn Node.js DB query when UI is visible and not in fullscreen exclusive mode
        if self._ui_active and not self.controller_url and (self._db_summary_apps is None or now - self._last_db_ts >= 10.0):
            if self._refresh_from_clash_db():
                self._last_db_ts = now

        data = None
        src = ""
        if self.controller_url:
            data = _fetch_connections_http(self.controller_url, self.controller_secret)
            src = self.controller_url
        else:
            pipe = _find_mihomo_pipe()
            if pipe:
                data = _fetch_connections_pipe(pipe)
                src = "Clash Party"
            else:
                # Try common local Mihomo HTTP ports
                for port in (9090, 9097):
                    try:
                        data = _fetch_connections_http(f"http://127.0.0.1:{port}", self.controller_secret)
                        src = f"Mihomo :{port}"
                        break
                    except Exception:
                        continue

        if data is None:
            with self._lock:
                self._connected = False
                self._source_label = "未检测到 Clash Party / Mihomo"
                self._last_error = "请确认 Clash Party 已启动，或在设置中填写外部控制器地址"
            return

        conns = data.get("connections") or []
        port_pid_map = _build_local_tcp_port_pid_map()
        now = time.time()
        dt = max(0.5, now - self._last_sample_ts) if self._last_sample_ts > 0 else 2.5
        self._last_sample_ts = now

        today = datetime.now().strftime("%Y-%m-%d")
        delta_up_total = 0
        delta_down_total = 0
        active_ids = set()

        with self._lock:
            self._connected = True
            self._source_label = src
            self._last_error = ""
            day_apps = self._data.setdefault("days", {}).setdefault(today, {})

            for c in conns:
                cid = str(c.get("id") or "")
                if not cid:
                    continue
                active_ids.add(cid)

                chains = c.get("chains") or []
                if not _is_proxied_chain(chains):
                    continue

                up = int(c.get("upload") or 0)
                down = int(c.get("download") or 0)
                prev_up, prev_down = self._conn_prev.get(cid, (0, 0))
                self._conn_prev[cid] = (up, down)

                d_up = max(0, up - prev_up)
                d_down = max(0, down - prev_down)
                if d_up == 0 and d_down == 0:
                    continue

                delta_up_total += d_up
                delta_down_total += d_down

                meta = c.get("metadata") or {}
                proc = str(meta.get("process") or meta.get("processPath") or "").strip()
                host = str(meta.get("host") or meta.get("destinationIP") or "").strip()

                if not proc:
                    try:
                        sport = int(meta.get("sourcePort") or 0)
                        pid = port_pid_map.get(sport, 0)
                        if pid:
                            proc = _pid_to_exe(pid, self._pid_cache)
                    except Exception:
                        pass

                app_name = _normalize_software(proc, host)
                mult = _parse_multiplier(chains)
                actual_delta = d_up + d_down
                billed_delta = actual_delta * mult

                rec = day_apps.setdefault(app_name, {"up": 0, "down": 0, "actual": 0, "billed": 0.0, "last_node": "", "mult": mult})
                rec["up"] = int(rec.get("up", 0)) + d_up
                rec["down"] = int(rec.get("down", 0)) + d_down
                rec["actual"] = int(rec.get("actual", 0)) + actual_delta
                rec["billed"] = float(rec.get("billed", 0.0)) + billed_delta
                rec["last_node"] = str(chains[0]) if chains else ""
                rec["mult"] = mult

            # Clean closed connections from previous map
            for old_id in list(self._conn_prev.keys()):
                if old_id not in active_ids:
                    self._conn_prev.pop(old_id, None)

            # Refresh pid cache periodically
            if len(self._pid_cache) > 512:
                self._pid_cache.clear()

            self._up_speed = delta_up_total / dt
            self._down_speed = delta_down_total / dt

            if now - self._last_save_ts >= 15.0:
                self._save_data()
                self._last_save_ts = now

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            active_now = self._ui_active
            if self._enabled and active_now:
                try:
                    self._poll_once()
                except Exception as e:
                    with self._lock:
                        self._connected = False
                        self._last_error = str(e)[:80]
            time.sleep(2.5 if active_now else 6.0)

    def get_summary(self) -> dict:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            if self._db_summary_apps is not None:
                # Subtract optional user reset baseline
                day_apps = {}
                for name, rec in self._db_summary_apps.items():
                    base = self._db_reset_offset.get(name) or {}
                    act = max(0, int(rec["actual"]) - int(base.get("actual", 0)))
                    bil = max(0.0, float(rec["billed"]) - float(base.get("billed", 0.0)))
                    up = max(0, int(rec["up"]) - int(base.get("up", 0)))
                    down = max(0, int(rec["down"]) - int(base.get("down", 0)))
                    if act > 0:
                        day_apps[name] = {
                            "actual": act, "billed": bil, "up": up, "down": down,
                            "mult": rec["mult"], "last_node": rec["last_node"],
                        }
            else:
                day_apps = (self._data.get("days") or {}).get(today) or {}

            items = []
            total_actual = 0
            total_billed = 0.0
            agy_actual = 0
            agy_billed = 0.0
            codex_actual = 0
            codex_billed = 0.0

            for name, rec in day_apps.items():
                act = int(rec.get("actual", 0))
                bil = float(rec.get("billed", act))
                up = int(rec.get("up", 0))
                down = int(rec.get("down", 0))
                # Use effective multiplier from current (post-reset) billed/actual ratio
                eff_mult = round(bil / act, 1) if act > 0 else float(rec.get("mult", 1.0))
                total_actual += act
                total_billed += bil
                if "反重力" in name:
                    agy_actual += act
                    agy_billed += bil
                if "Codex" in name:
                    codex_actual += act
                    codex_billed += bil
                items.append({
                    "name": name,
                    "actual": act,
                    "billed": bil,
                    "actual_text": format_bytes(act),
                    "billed_text": format_bytes(bil),
                    "up_text": format_bytes(up),
                    "down_text": format_bytes(down),
                    "mult": eff_mult,
                    "last_node": str(rec.get("last_node") or ""),
                })

            items.sort(key=lambda x: x["billed"], reverse=True)
            return {
                "enabled": self._enabled,
                "connected": self._connected,
                "source": self._source_label,
                "error": self._last_error,
                "total_actual": total_actual,
                "total_billed": total_billed,
                "total_actual_text": format_bytes(total_actual),
                "total_billed_text": format_bytes(total_billed),
                "direct_text": format_bytes(self._db_direct_bytes),
                "antigravity_actual_text": format_bytes(agy_actual),
                "antigravity_billed_text": format_bytes(agy_billed),
                "codex_actual_text": format_bytes(codex_actual),
                "codex_billed_text": format_bytes(codex_billed),
                "up_speed_text": format_bytes(self._up_speed) + "/s",
                "down_speed_text": format_bytes(self._down_speed) + "/s",
                "apps": items[:12],
            }
