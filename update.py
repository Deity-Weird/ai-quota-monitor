"""Auto-updater for AI Quota Monitor from GitHub (Deity-Weird/ai-quota-monitor).

Supports both Git-cloned workspaces and plain ZIP-extracted folders.
Never touches local config.json, history.json, or .venv/.
"""

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Tuple

from proc_utils import hidden_subprocess_kwargs

APP_DIR = Path(__file__).resolve().parent
PYTHONW = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
PIP_EXE = APP_DIR / ".venv" / "Scripts" / "pip.exe"
VERSION_FILE = APP_DIR / ".version_sha"

GITHUB_REPO = "Deity-Weird/ai-quota-monitor"
GITHUB_BRANCH = "main"
GITHUB_ATOM_URL = f"https://github.com/{GITHUB_REPO}/commits/{GITHUB_BRANCH}.atom"
GITHUB_API_COMMIT = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{GITHUB_BRANCH}"
GITHUB_ZIP_URL = f"https://github.com/{GITHUB_REPO}/archive/refs/heads/{GITHUB_BRANCH}.zip"

PROTECTED_NAMES = {"config.json", "history.json", "traffic_history.json", "accounts", ".venv", ".git", "__pycache__", ".version_sha"}


def _http_get_bytes(url: str, headers: dict, timeout: int = 20, retries: int = 3) -> bytes:
    """HTTP GET with retries (works with requests if available, or stdlib urllib)."""
    last_err = None
    try:
        import requests
    except Exception:
        requests = None

    for attempt in range(retries):
        try:
            if requests is not None:
                proxies = requests.utils.get_environ_proxies(url)
                if proxies:
                    proxies = {
                        k: ("http://" + v[len("https://"):])
                        if isinstance(v, str)
                        and v.lower().startswith(("https://127.0.0.1", "https://localhost", "https://[::1]"))
                        else v
                        for k, v in proxies.items()
                    }
                r = requests.get(url, headers=headers, timeout=timeout, proxies=proxies or None)
                r.raise_for_status()
                return r.content
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(0.8 * (attempt + 1))
    raise last_err or RuntimeError("HTTP request failed")


def get_local_sha() -> str:
    if (APP_DIR / ".git").exists() and shutil.which("git"):
        try:
            out = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=str(APP_DIR),
                text=True,
                stderr=subprocess.DEVNULL,
                **hidden_subprocess_kwargs(),
            ).strip()
            if out:
                return out
        except Exception:
            pass
    if VERSION_FILE.is_file():
        try:
            return VERSION_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            pass
    return ""


def _get_remote_commit_from_atom() -> Tuple[str, str, str]:
    """Fetch latest commit via GitHub Atom feed (no 60 req/hr API rate limit)."""
    raw = _http_get_bytes(
        GITHUB_ATOM_URL,
        headers={"User-Agent": "ai-quota-monitor-updater"},
        timeout=15,
        retries=3,
    )
    root = ET.fromstring(raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entry = root.find("a:entry", ns)
    if entry is None:
        raise RuntimeError("No commit entries in Atom feed")
    id_text = (entry.findtext("a:id", default="", namespaces=ns) or "").strip()
    sha = id_text.rsplit("/", 1)[-1].strip() if "/" in id_text else ""
    msg = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
    date_iso = (entry.findtext("a:updated", default="", namespaces=ns) or "").strip()
    if not sha:
        raise RuntimeError("Missing commit SHA in Atom feed")
    return sha, msg, date_iso


def get_remote_commit() -> Tuple[str, str, str]:
    """Returns (sha, short_message, date_iso). Prefers Atom feed to avoid 429 API limits."""
    try:
        return _get_remote_commit_from_atom()
    except Exception:
        pass

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ai-quota-monitor-updater"}
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    raw = _http_get_bytes(
        GITHUB_API_COMMIT,
        headers=headers,
        timeout=15,
        retries=3,
    )
    data = json.loads(raw.decode("utf-8"))
    sha = str(data.get("sha") or "").strip()
    commit = data.get("commit") or {}
    msg = str(commit.get("message") or "").splitlines()[0].strip()
    date_iso = str(((commit.get("committer") or {}).get("date")) or "")
    return sha, msg, date_iso


def check_for_update() -> Tuple[bool, str, str, str]:
    """Returns (has_update, local_sha, remote_sha, commit_msg)."""
    local_sha = get_local_sha()
    remote_sha, msg, _ = get_remote_commit()
    if not remote_sha:
        return False, local_sha, "", ""
    has_update = (not local_sha) or (local_sha[:12] != remote_sha[:12])
    return has_update, local_sha, remote_sha, msg


def _stop_running_instances() -> None:
    """Stop only main.py and watcher.py — NEVER kill update.py itself!"""
    if sys.platform != "win32":
        return
    own_pid = os.getpid()
    ps = (
        f"$own = {own_pid}; "
        "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | "
        "Where-Object { $_.ProcessId -ne $own -and ($_.CommandLine -like '*ai-quota-monitor*main.py*' -or $_.CommandLine -like '*ai-quota-monitor*watcher.py*') } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        check=False,
        **hidden_subprocess_kwargs(),
    )
    time.sleep(0.5)


def _restart_app() -> None:
    exe = str(PYTHONW if PYTHONW.is_file() else sys.executable)
    subprocess.Popen([exe, str(APP_DIR / "main.py")], cwd=str(APP_DIR), close_fds=True, **hidden_subprocess_kwargs())
    if (APP_DIR / "watcher.py").is_file():
        subprocess.Popen([exe, str(APP_DIR / "watcher.py")], cwd=str(APP_DIR), close_fds=True, **hidden_subprocess_kwargs())


def _update_via_git() -> bool:
    if not ((APP_DIR / ".git").exists() and shutil.which("git")):
        return False
    subprocess.run(["git", "fetch", "origin", GITHUB_BRANCH], cwd=str(APP_DIR), check=True, **hidden_subprocess_kwargs())
    subprocess.run(["git", "reset", "--hard", f"origin/{GITHUB_BRANCH}"], cwd=str(APP_DIR), check=True, **hidden_subprocess_kwargs())
    return True


def _update_via_zip(remote_sha: str) -> None:
    content = _http_get_bytes(
        GITHUB_ZIP_URL,
        headers={"User-Agent": "ai-quota-monitor-updater"},
        timeout=35,
        retries=3,
    )
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        members = zf.namelist()
        if not members:
            raise RuntimeError("Downloaded archive is empty")
        prefix = members[0].split("/")[0] + "/"
        for member in members:
            if not member.startswith(prefix) or member.endswith("/"):
                continue
            rel = member[len(prefix):]
            if not rel:
                continue
            top_name = rel.split("/")[0]
            if top_name in PROTECTED_NAMES:
                continue
            dest = APP_DIR / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
    if remote_sha:
        VERSION_FILE.write_text(remote_sha, encoding="utf-8")


def perform_update(restart: bool = True, force: bool = False) -> str:
    remote_sha = ""
    msg = ""
    try:
        has_update, local_sha, remote_sha, msg = check_for_update()
        if not has_update and not force:
            return f"已是最新版本 ({remote_sha[:7]})：{msg}"
    except Exception:
        # Fallback: even if remote version check is rate-limited/failed, proceed to update directly
        pass

    if restart:
        _stop_running_instances()

    used_git = False
    try:
        used_git = _update_via_git()
    except Exception:
        used_git = False

    if not used_git:
        _update_via_zip(remote_sha)

    # Always ensure requirements are up to date (fast no-op if already satisfied)
    req_path = APP_DIR / "requirements.txt"
    if req_path.is_file() and PIP_EXE.is_file():
        subprocess.run(
            [str(PIP_EXE), "install", "--quiet", "-r", str(req_path)],
            cwd=str(APP_DIR),
            check=False,
            **hidden_subprocess_kwargs(),
        )

    if restart:
        _restart_app()

    mode = "Git" if used_git else "ZIP"
    ver_label = f"{remote_sha[:7]}（{msg}）" if remote_sha else "最新版本"
    return f"已通过 {mode} 更新到 {ver_label}，并已重启悬浮窗。"


def main():
    parser = argparse.ArgumentParser(description="Update AI Quota Monitor from GitHub")
    parser.add_argument("--check", action="store_true", help="Only check whether a newer version exists")
    parser.add_argument("--force", action="store_true", help="Force re-download/update even if SHA matches")
    parser.add_argument("--no-restart", action="store_true", help="Do not restart running app after update")
    args = parser.parse_args()

    try:
        if args.check:
            has_upd, local_sha, remote_sha, msg = check_for_update()
            print(json.dumps({
                "has_update": has_upd,
                "local_sha": local_sha[:7] if local_sha else "",
                "remote_sha": remote_sha[:7] if remote_sha else "",
                "message": msg,
            }, ensure_ascii=False))
            return

        result = perform_update(restart=not args.no_restart, force=args.force)
        print(result)
    except Exception as e:
        print(f"更新失败: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
