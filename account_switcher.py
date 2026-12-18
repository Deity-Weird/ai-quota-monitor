"""Account quick-switching helpers for Codex (multi-slot auth.json) and Antigravity (agy CLI)."""

import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Dict, List, Optional
import uuid

from setup_helper import _open_powershell_script, find_agy_exe, find_codex_cli

APP_DIR = Path(__file__).resolve().parent
CODEX_SLOTS_DIR = APP_DIR / "accounts" / "codex"
CODEX_META_FILE = CODEX_SLOTS_DIR / "index.json"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _atomic_write_json(path: Path, data: object) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def _decode_jwt_payload(token: str) -> dict:
    if not token or token.count(".") < 2:
        return {}
    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        raw = base64.urlsafe_b64decode(seg.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8", "ignore"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def parse_codex_auth_metadata(auth_path: Path) -> dict:
    """Safely extract non-secret metadata (email, plan, account_id) from Codex auth.json."""
    path_str = str(auth_path)
    if not auth_path or not auth_path.is_file():
        return {
            "exists": False,
            "has_token": False,
            "email": "",
            "plan": "",
            "account_id": "",
            "auth_mode": "",
            "path": path_str,
        }
    try:
        with open(auth_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Invalid JSON object")
        tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
        access_token = (tokens.get("access_token") or data.get("access_token") or "").strip()
        id_token = (tokens.get("id_token") or "").strip()
        payload = _decode_jwt_payload(id_token)
        auth_claims = payload.get("https://api.openai.com/auth")
        if not isinstance(auth_claims, dict):
            auth_claims = {}

        email = str(payload.get("email") or "").strip()
        plan = str(auth_claims.get("chatgpt_plan_type") or "").strip().upper()
        account_id = str(
            tokens.get("account_id")
            or data.get("account_id")
            or auth_claims.get("chatgpt_account_id")
            or ""
        ).strip()
        auth_mode = str(data.get("auth_mode") or "").strip()
        return {
            "exists": True,
            "has_token": bool(access_token),
            "email": email,
            "plan": plan,
            "account_id": account_id,
            "auth_mode": auth_mode,
            "path": path_str,
        }
    except Exception:
        return {
            "exists": True,
            "has_token": False,
            "email": "",
            "plan": "",
            "account_id": "",
            "auth_mode": "",
            "path": path_str,
        }


def _load_codex_index() -> List[dict]:
    if not CODEX_META_FILE.is_file():
        return []
    try:
        with open(CODEX_META_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict) and x.get("id")]
    except Exception:
        pass
    return []


def _save_codex_index(items: List[dict]) -> None:
    _atomic_write_json(CODEX_META_FILE, items)


def _match_slot(items: List[dict], account_id: str, email: str) -> Optional[dict]:
    acct = (account_id or "").strip()
    mail = (email or "").strip().lower()
    if acct:
        for item in items:
            if str(item.get("account_id") or "").strip() == acct:
                return item
    if mail:
        for item in items:
            if str(item.get("email") or "").strip().lower() == mail:
                return item
    return None


def _slot_file_path(slot_id: str) -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", slot_id or "")
    return CODEX_SLOTS_DIR / f"{safe_id}.json"


def _sync_active_slot_if_matched(auth_path: Path, items: List[dict], exclude_slot_id: str = "") -> List[dict]:
    """Refresh stored slot copy with latest auth.json if current auth matches a saved slot."""
    current = parse_codex_auth_metadata(auth_path)
    if not current.get("has_token"):
        return items
    matched = _match_slot(items, current.get("account_id", ""), current.get("email", ""))
    if not matched or matched.get("id") == exclude_slot_id:
        return items
    slot_file = _slot_file_path(matched["id"])
    try:
        raw_text = auth_path.read_text(encoding="utf-8")
        _atomic_write_text(slot_file, raw_text)
        matched["email"] = current.get("email") or matched.get("email", "")
        matched["plan"] = current.get("plan") or matched.get("plan", "")
        matched["account_id"] = current.get("account_id") or matched.get("account_id", "")
        matched["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        _save_codex_index(items)
    except Exception:
        pass
    return items


def list_codex_accounts(auth_path: Path) -> dict:
    """List saved Codex slots and current active metadata (no plaintext tokens)."""
    current = parse_codex_auth_metadata(auth_path)
    items = _load_codex_index()
    valid_items: List[dict] = []
    dirty = False
    for item in items:
        sf = _slot_file_path(item.get("id", ""))
        if sf.is_file():
            valid_items.append(item)
        else:
            dirty = True
    if dirty:
        _save_codex_index(valid_items)

    active_slot = (
        _match_slot(valid_items, current.get("account_id", ""), current.get("email", ""))
        if current.get("has_token")
        else None
    )
    active_slot_id = active_slot["id"] if active_slot else ""

    safe_slots = []
    for item in valid_items:
        acct = str(item.get("account_id") or "")
        safe_slots.append({
            "id": item.get("id", ""),
            "label": item.get("label") or item.get("email") or "未命名账号",
            "email": item.get("email", ""),
            "plan": item.get("plan", ""),
            "account_id_short": acct[:8] if acct else "",
            "saved_at": item.get("saved_at", ""),
            "is_active": item.get("id") == active_slot_id,
        })

    safe_current = {
        "exists": current["exists"],
        "has_token": current["has_token"],
        "email": current["email"],
        "plan": current["plan"],
        "account_id_short": current["account_id"][:8] if current["account_id"] else "",
        "auth_mode": current["auth_mode"],
        "path": current["path"],
    }
    return {
        "current": safe_current,
        "active_slot_id": active_slot_id,
        "slots": safe_slots,
    }


def save_current_codex_slot(auth_path: Path, label: str = "") -> dict:
    """Save or update the current Codex auth.json into a local slot."""
    current = parse_codex_auth_metadata(auth_path)
    if not current.get("exists") or not current.get("has_token"):
        return {
            "ok": False,
            "error": "当前未检测到有效的 Codex 登录凭证，请先登录 Codex。",
            "data": list_codex_accounts(auth_path),
        }

    raw_text = auth_path.read_text(encoding="utf-8")
    items = _load_codex_index()
    items = [it for it in items if _slot_file_path(it.get("id", "")).is_file()]

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    clean_label = (label or "").strip()
    email = current.get("email", "")
    plan = current.get("plan", "")
    account_id = current.get("account_id", "")

    matched = _match_slot(items, account_id, email)
    if matched:
        slot_id = matched["id"]
        if clean_label:
            matched["label"] = clean_label
        matched["email"] = email or matched.get("email", "")
        matched["plan"] = plan or matched.get("plan", "")
        matched["account_id"] = account_id or matched.get("account_id", "")
        matched["saved_at"] = now_str
        msg = f"已更新账号槽位：{matched['label']}"
    else:
        slot_id = "cx_" + uuid.uuid4().hex[:8]
        default_name = (email.split("@")[0] if email else f"账号-{len(items) + 1}")
        final_label = clean_label or default_name
        items.append({
            "id": slot_id,
            "label": final_label,
            "email": email,
            "plan": plan,
            "account_id": account_id,
            "saved_at": now_str,
        })
        msg = f"已保存当前账号为：{final_label}"

    _atomic_write_text(_slot_file_path(slot_id), raw_text)
    _save_codex_index(items)
    return {"ok": True, "message": msg, "data": list_codex_accounts(auth_path)}


def switch_codex_slot(auth_path: Path, slot_id: str) -> dict:
    """Switch active Codex auth.json atomically while backing up/refreshing current session."""
    items = _load_codex_index()
    target = next((it for it in items if it.get("id") == slot_id), None)
    if not target:
        return {"ok": False, "error": "未找到目标账号槽位", "data": list_codex_accounts(auth_path)}

    target_file = _slot_file_path(slot_id)
    if not target_file.is_file():
        return {"ok": False, "error": "目标槽位凭证文件已丢失", "data": list_codex_accounts(auth_path)}

    target_meta = parse_codex_auth_metadata(target_file)
    if not target_meta.get("has_token"):
        return {"ok": False, "error": "目标槽位凭证无效或缺少 Token", "data": list_codex_accounts(auth_path)}

    # Keep current session safe before overwriting auth_path
    cur_meta = parse_codex_auth_metadata(auth_path)
    if cur_meta.get("has_token"):
        matched_cur = _match_slot(items, cur_meta.get("account_id", ""), cur_meta.get("email", ""))
        if matched_cur:
            items = _sync_active_slot_if_matched(auth_path, items, exclude_slot_id=slot_id)
        else:
            auto_name = f"自动备份-{(cur_meta.get('email') or '').split('@')[0] or '当前号'}"
            save_current_codex_slot(auth_path, label=auto_name)

    target_raw = target_file.read_text(encoding="utf-8")
    _atomic_write_text(auth_path, target_raw)
    target_label = target.get("label") or target.get("email") or "目标账号"
    return {
        "ok": True,
        "message": f"已切换到 {target_label}（若 Codex 已打开请重启或新开对话生效）",
        "data": list_codex_accounts(auth_path),
    }


def delete_codex_slot(auth_path: Path, slot_id: str) -> dict:
    """Remove a saved Codex slot from local storage without touching active auth.json."""
    items = _load_codex_index()
    remaining = []
    removed_label = ""
    for it in items:
        if it.get("id") == slot_id:
            removed_label = it.get("label") or it.get("email") or slot_id
        else:
            remaining.append(it)

    sf = _slot_file_path(slot_id)
    if sf.is_file():
        try:
            sf.unlink()
        except Exception:
            pass
    _save_codex_index(remaining)
    msg = f"已移除槽位：{removed_label}（不影响当前活跃登录）" if removed_label else "槽位已移除"
    return {"ok": True, "message": msg, "data": list_codex_accounts(auth_path)}


def launch_codex_new_login(auth_path: Path) -> dict:
    """Back up current Codex auth if valid, then launch official `codex logout && codex login`."""
    cur = parse_codex_auth_metadata(auth_path)
    if cur.get("has_token"):
        save_current_codex_slot(auth_path, label="")

    cli = find_codex_cli()
    if cli:
        ps = (
            "Write-Host '已为当前账号保留本地备份，正在注销并启动 Codex 新账号登录...' -ForegroundColor Cyan; "
            "codex logout; "
            "codex login; "
            "Write-Host ''; "
            "Write-Host '登录成功后请回到 AI 额度监控，点击「保存当前账号」创建新槽位。' -ForegroundColor Yellow"
        )
    else:
        ps = (
            "Write-Host '未检测到 Codex CLI，正在安装 @openai/codex 并启动登录...' -ForegroundColor Cyan; "
            "npm install -g @openai/codex; "
            "codex login; "
            "Write-Host ''; "
            "Write-Host '登录成功后请回到 AI 额度监控，点击「保存当前账号」创建新槽位。' -ForegroundColor Yellow"
        )
    _open_powershell_script("Codex 登录新账号", ps)
    return {
        "ok": True,
        "message": "已打开 Codex 官方登录窗口，登录完成后点击「保存当前账号」即可加入切换列表。",
        "data": list_codex_accounts(auth_path),
    }


def get_antigravity_account_info() -> dict:
    """Inspect current Antigravity signed-in Google account via `agy login --status`."""
    agy = find_agy_exe()
    if not agy:
        return {
            "installed": False,
            "signed_in": False,
            "email": "",
            "detail": "未安装 Antigravity CLI (agy)",
        }

    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
        p = subprocess.run(
            [agy, "login", "--status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=creationflags,
        )
        out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
        first_line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
        m = re.search(r"Signed in as\s+([^\s(]+)", out, re.IGNORECASE)
        email = m.group(1).strip() if m else ""
        signed_in = bool(email) or (p.returncode == 0 and "signed in" in out.lower())
        return {
            "installed": True,
            "signed_in": signed_in,
            "email": email,
            "detail": first_line or ("已登录" if signed_in else "未登录"),
        }
    except Exception as e:
        return {
            "installed": True,
            "signed_in": False,
            "email": "",
            "detail": f"状态检测失败: {str(e)[:45]}",
        }


def launch_antigravity_switch_login() -> dict:
    """Launch official `agy logout && agy login` in a visible PowerShell window."""
    agy = find_agy_exe()
    if not agy:
        return {
            "ok": False,
            "error": "未检测到 Antigravity CLI (agy)，请先在「令牌与平台」中安装。",
        }

    escaped = agy.replace("'", "''")
    ps = (
        f"$agy = '{escaped}'; "
        "Write-Host '正在执行反重力账号切换（官方 agy logout -> agy login）...' -ForegroundColor Cyan; "
        "& $agy logout; "
        "Write-Host '请在弹出的浏览器页面选择要切换的 Google 账号完成授权...' -ForegroundColor Yellow; "
        "& $agy login"
    )
    _open_powershell_script("反重力 (Antigravity) 切换账号", ps)
    return {
        "ok": True,
        "message": "已打开官方授权窗口，请在浏览器选择目标 Google 账号，完成后点刷新即可。",
    }
