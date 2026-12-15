"""Auto-discovery and official one-click setup helpers for Codex and Antigravity."""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class ScanResult:
    codex_auth_path: str = ""
    codex_has_token: bool = False
    codex_cli_path: str = ""
    agy_exe_path: str = ""
    agy_ready: bool = False
    agy_detail: str = ""
    deepseek_env_key: str = ""


def find_codex_auth_file() -> Optional[Path]:
    home = Path.home()
    candidates = [
        home / ".codex" / "auth.json",
        Path(os.environ.get("APPDATA", "")) / "codex" / "auth.json",
        Path(os.environ.get("LOCALAPPDATA", "")) / "codex" / "auth.json",
        home / ".config" / "codex" / "auth.json",
    ]
    for p in candidates:
        try:
            if p.is_file():
                return p
        except Exception:
            continue
    return None


def find_codex_cli() -> Optional[str]:
    found = shutil.which("codex")
    if found:
        return found
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        for name in ("codex.cmd", "codex.ps1", "codex.exe"):
            cand = Path(appdata) / "npm" / name
            if cand.is_file():
                return str(cand)
    return None


def find_agy_exe() -> Optional[str]:
    found = shutil.which("agy")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "agy" / "bin" / "agy.exe"
        if cand.is_file():
            return str(cand)
    home_bin = Path.home() / ".local" / "bin" / "agy.exe"
    if home_bin.is_file():
        return str(home_bin)
    return None


def scan_local_credentials() -> ScanResult:
    res = ScanResult()
    res.deepseek_env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()

    # 1. Codex auth.json & CLI
    auth_file = find_codex_auth_file()
    if auth_file:
        res.codex_auth_path = str(auth_file)
        try:
            with open(auth_file, "r", encoding="utf-8") as f:
                d = json.load(f)
            tokens = d.get("tokens") or {}
            tok = (tokens.get("access_token") or d.get("access_token") or "").strip()
            res.codex_has_token = bool(tok)
        except Exception:
            res.codex_has_token = False

    cli = find_codex_cli()
    if cli:
        res.codex_cli_path = cli

    # 2. Antigravity CLI (agy)
    agy = find_agy_exe()
    if agy:
        res.agy_exe_path = agy
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
            p = subprocess.run(
                [agy, "usage", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=creationflags,
            )
            if p.returncode == 0 and "groups" in (p.stdout or ""):
                res.agy_ready = True
                res.agy_detail = "已就绪（已共享反重力登录）"
            else:
                res.agy_ready = False
                res.agy_detail = "已安装 agy，但尚未完成登录"
        except Exception as e:
            res.agy_ready = False
            res.agy_detail = f"检测异常: {str(e)[:40]}"
    else:
        res.agy_detail = "未安装 Antigravity CLI (agy)"

    return res


def _open_powershell_script(title: str, ps_commands: str) -> None:
    if sys.platform != "win32":
        return
    full_cmd = (
        f"$Host.UI.RawUI.WindowTitle = '{title}'; "
        f"{ps_commands}; "
        "Write-Host ''; "
        "Write-Host '完成后可直接关闭此窗口，并在 AI 额度监控中点击刷新。' -ForegroundColor Green; "
        "Pause"
    )
    subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", full_cmd],
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010),
    )


def launch_codex_setup() -> None:
    """Install @openai/codex if needed, then run official `codex login`."""
    cli = find_codex_cli()
    if cli:
        ps = (
            "Write-Host '检测到已安装 Codex CLI，正在启动官方登录...' -ForegroundColor Cyan; "
            "codex login"
        )
    else:
        ps = (
            "Write-Host '未检测到 Codex CLI，正在通过 npm 安装 @openai/codex ...' -ForegroundColor Cyan; "
            "npm install -g @openai/codex; "
            "Write-Host '安装完成，正在启动 codex login ...' -ForegroundColor Cyan; "
            "codex login"
        )
    _open_powershell_script("Codex 令牌安装与登录", ps)


def launch_antigravity_setup() -> None:
    """Install official Antigravity CLI (`agy`) if missing, then verify or sign in."""
    agy = find_agy_exe()
    if not agy:
        ps = (
            "Write-Host '正在安装官方 Antigravity CLI (agy)...' -ForegroundColor Cyan; "
            "irm https://antigravity.google/cli/install.ps1 | iex; "
            "$agy = Join-Path $env:LOCALAPPDATA 'agy\\bin\\agy.exe'; "
            "if (Test-Path $agy) { "
            "  Write-Host '正在验证反重力登录与额度...' -ForegroundColor Cyan; "
            "  & $agy usage; "
            "  if ($LASTEXITCODE -ne 0) { Write-Host '请按提示完成反重力登录:' -ForegroundColor Yellow; & $agy } "
            "}"
        )
    else:
        ps = (
            f"$agy = '{agy}'; "
            "Write-Host '正在检查反重力额度状态...' -ForegroundColor Cyan; "
            "& $agy usage; "
            "if ($LASTEXITCODE -ne 0) { "
            "  Write-Host '尚未登录，正在启动 agy 登录向导...' -ForegroundColor Yellow; "
            "  & $agy "
            "}"
        )
    _open_powershell_script("反重力 (Antigravity) 令牌安装与检测", ps)
