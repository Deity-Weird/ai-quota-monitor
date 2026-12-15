"""Auto-updater for AI Quota Monitor from GitHub (Deity-Weird/ai-quota-monitor).

Supports both Git-cloned workspaces and plain ZIP-extracted folders.
Never touches local config.json or .venv/.
"""

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Optional, Tuple

import requests

APP_DIR = Path(__file__).resolve().parent
PYTHONW = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
PIP_EXE = APP_DIR / ".venv" / "Scripts" / "pip.exe"
VERSION_FILE = APP_DIR / ".version_sha"

GITHUB_REPO = "Deity-Weird/ai-quota-monitor"
GITHUB_BRANCH = "main"
GITHUB_API_COMMIT = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{GITHUB_BRANCH}"
GITHUB_ZIP_URL = f"https://github.com/{GITHUB_REPO}/archive/refs/heads/{GITHUB_BRANCH}.zip"

PROTECTED_NAMES = {"config.json", ".venv", ".git", "__pycache__", ".version_sha"}


def get_local_sha() -> str:
    if (APP_DIR / ".git").exists() and shutil.which("git"):
        try:
            out = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=str(APP_DIR),
                text=True,
                stderr=subprocess.DEVNULL,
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


def get_remote_commit() -> Tuple[str, str, str]:
    """Returns (sha, short_message, date_iso)."""
    r = requests.get(
        GITHUB_API_COMMIT,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "ai-quota-monitor-updater"},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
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
    if sys.platform != "win32":
        return
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | "
        "Where-Object { $_.CommandLine -like '*ai-quota-monitor*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        check=False,
    )
    time.sleep(0.5)


def _restart_app() -> None:
    exe = str(PYTHONW if PYTHONW.is_file() else sys.executable)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    subprocess.Popen([exe, str(APP_DIR / "main.py")], cwd=str(APP_DIR), creationflags=creationflags, close_fds=True)
    if (APP_DIR / "watcher.py").is_file():
        subprocess.Popen([exe, str(APP_DIR / "watcher.py")], cwd=str(APP_DIR), creationflags=creationflags, close_fds=True)


def _update_via_git() -> bool:
    if not ((APP_DIR / ".git").exists() and shutil.which("git")):
        return False
    subprocess.run(["git", "fetch", "origin", GITHUB_BRANCH], cwd=str(APP_DIR), check=True)
    subprocess.run(["git", "reset", "--hard", f"origin/{GITHUB_BRANCH}"], cwd=str(APP_DIR), check=True)
    return True


def _update_via_zip(remote_sha: str) -> None:
    r = requests.get(GITHUB_ZIP_URL, timeout=30)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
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
    has_update, local_sha, remote_sha, msg = check_for_update()
    if not has_update and not force:
        return f"已是最新版本 ({remote_sha[:7]})：{msg}"

    old_req = ""
    req_path = APP_DIR / "requirements.txt"
    if req_path.is_file():
        old_req = req_path.read_text(encoding="utf-8", errors="ignore")

    if restart:
        _stop_running_instances()

    used_git = False
    try:
        used_git = _update_via_git()
    except Exception:
        used_git = False

    if not used_git:
        _update_via_zip(remote_sha)

    new_req = req_path.read_text(encoding="utf-8", errors="ignore") if req_path.is_file() else ""
    if new_req != old_req and PIP_EXE.is_file():
        subprocess.run([str(PIP_EXE), "install", "--quiet", "-r", str(req_path)], cwd=str(APP_DIR), check=False)

    if restart:
        _restart_app()

    mode = "Git" if used_git else "ZIP"
    return f"已通过 {mode} 更新到 {remote_sha[:7]}（{msg}），并已重启悬浮窗。"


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
