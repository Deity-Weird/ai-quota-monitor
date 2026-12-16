import ctypes
from ctypes import wintypes
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

import requests

from config import AppConfig
from history import (
    format_tokens,
    get_antigravity_daily_series,
    get_antigravity_today_tokens,
    get_balance_daily_series,
    get_codex_daily_series,
    get_codex_today_tokens,
    record_and_summarize,
)

HTTP_TIMEOUT = 20
AGY_TIMEOUT = 35


def _sanitized_proxies(url: str) -> Optional[dict]:
    """Fix Windows system proxy 'https://127.0.0.1:PORT' -> 'http://127.0.0.1:PORT'.

    Windows Registry stores ProxyServer without a scheme (e.g. '127.0.0.1:7890'),
    which Python's urllib.request.getproxies() maps to 'https://127.0.0.1:7890'
    for HTTPS URLs. Modern urllib3 then attempts TLS-to-proxy and fails with
    SSLEOFError against local HTTP proxies (Clash Party, Clash Verge, v2rayN).
    """
    proxies = requests.utils.get_environ_proxies(url)
    if not proxies:
        return None
    fixed = {}
    for k, v in proxies.items():
        if isinstance(v, str) and v.lower().startswith(
            ("https://127.0.0.1", "https://localhost", "https://[::1]")
        ):
            fixed[k] = "http://" + v[len("https://"):]
        else:
            fixed[k] = v
    return fixed


def _http_get(url: str, **kwargs) -> requests.Response:
    if "proxies" not in kwargs:
        proxies = _sanitized_proxies(url)
        if proxies is not None:
            kwargs["proxies"] = proxies
    return requests.get(url, **kwargs)


def _http_post(url: str, **kwargs) -> requests.Response:
    if "proxies" not in kwargs:
        proxies = _sanitized_proxies(url)
        if proxies is not None:
            kwargs["proxies"] = proxies
    return requests.post(url, **kwargs)


def _friendly_error(err: Exception) -> str:
    msg = str(err)
    low = msg.lower()
    if isinstance(err, subprocess.TimeoutExpired) or "timed out" in low or "timeout" in low:
        return "请求超时，请检查代理或网络"
    if "proxyerror" in low or "proxy" in low:
        return "代理连接失败，请检查系统代理"
    if "max retries exceeded" in low or "connectionerror" in low or "getaddrinfo" in low:
        return "网络连接失败，请检查代理或网络"
    return msg[:70]


@dataclass
class QuotaBar:
    label: str
    remaining_pct: float  # 0.0 to 100.0
    detail: str = ""


@dataclass
class ProviderStatus:
    key: str  # "deepseek" | "codex" | "gemini" | "claude" | "openrouter" | "siliconflow" | "oneapi"
    name: str
    badge: str = ""
    headline: str = "--"
    subtext: str = ""
    compact_text: str = "--"
    tokens_text: str = ""
    daily_spend_text: str = ""
    sparkline: List[float] = field(default_factory=list)
    daily_history: List[dict] = field(default_factory=list)
    total_7d_text: str = ""
    total_30d_text: str = ""
    numeric_value: Optional[float] = None
    is_balance: bool = False
    currency_symbol: str = "¥"
    bars: List[QuotaBar] = field(default_factory=list)
    state: str = "idle"  # "ok" | "warn" | "error" | "unconfigured"
    error: str = ""
    updated_at: float = 0.0


def _format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    sec = int(max(0, seconds))
    if sec < 60:
        return f"{sec}秒后重置"
    mins = sec // 60
    if mins < 60:
        return f"{mins}分钟后重置"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f"{hours}小时{rem_mins}分后重置" if rem_mins else f"{hours}小时后重置"
    days = hours // 24
    rem_hours = hours % 24
    return f"{days}天{rem_hours}小时后重置" if rem_hours else f"{days}天后重置"


def _seconds_until_iso(iso_str: Optional[str]) -> Optional[float]:
    if not iso_str:
        return None
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None


def _window_label(limit_seconds: Optional[int], default_label: str) -> str:
    if not limit_seconds:
        return default_label
    hours = round(limit_seconds / 3600)
    if hours <= 6:
        return f"{hours}小时窗口"
    if hours % 24 == 0:
        days = hours // 24
        return "7天窗口" if days == 7 else f"{days}天窗口"
    return f"{hours}小时窗口"


def fetch_deepseek(cfg: AppConfig) -> ProviderStatus:
    now = time.time()
    api_key = (cfg.deepseek_api_key or "").strip()
    if not api_key:
        return ProviderStatus(
            key="deepseek",
            name="DeepSeek",
            badge="API",
            headline="未配置 Key",
            subtext="点击右上角 ⚙ 填入 DeepSeek API Key",
            compact_text="未配置",
            state="unconfigured",
            updated_at=now,
        )

    try:
        resp = _http_get(
            "https://api.deepseek.com/user/balance",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            },
            timeout=HTTP_TIMEOUT,
        )
        if resp.status_code == 401:
            return ProviderStatus(
                key="deepseek",
                name="DeepSeek",
                badge="API",
                headline="鉴权失败",
                subtext="API Key 无效或已过期",
                compact_text="Key无效",
                state="error",
                error="HTTP 401",
                updated_at=now,
            )
        resp.raise_for_status()
        data = resp.json()
        is_available = bool(data.get("is_available", False))
        infos = data.get("balance_infos") or []

        if not infos:
            return ProviderStatus(
                key="deepseek",
                name="DeepSeek",
                badge="API",
                headline="¥0.00",
                subtext="账户暂无余额记录",
                compact_text="¥0.00",
                state="warn" if not is_available else "ok",
                updated_at=now,
            )

        # Prefer CNY if multiple currencies exist
        chosen = next((i for i in infos if i.get("currency") == "CNY"), infos[0])
        currency = chosen.get("currency", "CNY")
        symbol = "¥" if currency == "CNY" else ("$" if currency == "USD" else f"{currency} ")

        total = float(chosen.get("total_balance", 0) or 0)
        topped = float(chosen.get("topped_up_balance", 0) or 0)
        granted = float(chosen.get("granted_balance", 0) or 0)

        headline = f"{symbol}{total:.2f}"
        subtext = f"充值 {symbol}{topped:.2f} · 赠送 {symbol}{granted:.2f}"
        if not is_available:
            subtext += " · 余额不足"

        state = "ok"
        if not is_available or total <= 0:
            state = "error"
        elif total < cfg.notify_low_balance_cny:
            state = "warn"

        daily_txt, spark = record_and_summarize("deepseek", total, is_balance=True, currency_symbol=symbol)
        # Estimate tokens from today's spend (~¥3/1M blended DeepSeek rate, ~75% in / 25% out)
        tokens_txt = "今日 0 tokens (入 0 · 出 0)"
        if "今日消耗" in daily_txt:
            try:
                spent_val = float(daily_txt.replace("今日消耗", "").replace(symbol, "").strip())
                if spent_val > 0:
                    est_tok = (spent_val / 3.0) * 1_000_000 if currency == "CNY" else (spent_val / 0.42) * 1_000_000
                    est_in = est_tok * 0.78
                    est_out = est_tok * 0.22
                    tokens_txt = f"估算 {format_tokens(est_tok)} tokens (入 {format_tokens(est_in)} · 出 {format_tokens(est_out)})"
            except Exception:
                pass

        daily_hist = get_balance_daily_series("deepseek", symbol, 30)
        sum_7d = sum(x["value"] for x in daily_hist[-7:])
        sum_30d = sum(x["value"] for x in daily_hist)

        return ProviderStatus(
            key="deepseek",
            name="DeepSeek",
            badge=currency,
            headline=headline,
            subtext=subtext,
            compact_text=headline,
            tokens_text=tokens_txt,
            daily_spend_text=daily_txt,
            sparkline=spark,
            daily_history=daily_hist,
            total_7d_text=f"{symbol}{sum_7d:.2f}",
            total_30d_text=f"{symbol}{sum_30d:.2f}",
            numeric_value=total,
            is_balance=True,
            currency_symbol=symbol,
            state=state,
            updated_at=now,
        )
    except Exception as e:
        return ProviderStatus(
            key="deepseek",
            name="DeepSeek",
            badge="API",
            headline="获取失败",
            subtext=_friendly_error(e),
            compact_text="错误",
            state="error",
            error=str(e),
            updated_at=now,
        )


def _read_codex_credentials(cfg: AppConfig) -> Tuple[str, str, str]:
    """Returns (access_token, account_id, source_hint)."""
    manual_token = (cfg.codex_access_token or "").strip()
    manual_acct = (cfg.codex_account_id or "").strip()
    if manual_token:
        return manual_token, manual_acct, "手动配置"

    auth_path = Path(cfg.codex_auth_path).expanduser()
    if not auth_path.is_file():
        return "", "", ""

    try:
        with open(auth_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        tokens = data.get("tokens") or {}
        access_token = (tokens.get("access_token") or data.get("access_token") or "").strip()
        account_id = (tokens.get("account_id") or data.get("account_id") or manual_acct).strip()
        return access_token, account_id, auth_path.name
    except Exception:
        return "", "", ""


def fetch_codex(cfg: AppConfig) -> ProviderStatus:
    now = time.time()
    access_token, account_id, _ = _read_codex_credentials(cfg)
    if not access_token:
        return ProviderStatus(
            key="codex",
            name="Codex (GPT)",
            badge="未登录",
            headline="未检测到凭证",
            subtext="请先运行 codex login 或在 ⚙ 设置中配置",
            compact_text="未配置",
            state="unconfigured",
            updated_at=now,
        )

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "User-Agent": "codex-cli/1.0",
    }
    if account_id:
        headers["ChatGPT-Account-Id"] = account_id

    try:
        resp = None
        last_exc = None
        for attempt in range(2):
            try:
                resp = _http_get(
                    "https://chatgpt.com/backend-api/wham/usage",
                    headers=headers,
                    timeout=HTTP_TIMEOUT,
                )
                break
            except requests.RequestException as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(1.0)
        if resp is None:
            raise last_exc or RuntimeError("request failed")
        if resp.status_code in (401, 403):
            return ProviderStatus(
                key="codex",
                name="Codex (GPT)",
                badge="已过期",
                headline="登录已过期",
                subtext="请在终端重新运行 codex login 刷新令牌",
                compact_text="已过期",
                state="error",
                error=f"HTTP {resp.status_code}",
                updated_at=now,
            )
        resp.raise_for_status()
        data = resp.json()

        plan_raw = str(data.get("plan_type") or "plus").strip().upper()
        rate_limit = data.get("rate_limit") or {}
        primary = rate_limit.get("primary_window")
        secondary = rate_limit.get("secondary_window")
        limit_reached = bool(rate_limit.get("limit_reached", False))

        bars: List[QuotaBar] = []
        min_rem = 100.0

        if isinstance(primary, dict):
            used = float(primary.get("used_percent", 0) or 0)
            rem = max(0.0, min(100.0, 100.0 - used))
            min_rem = min(min_rem, rem)
            lbl = _window_label(primary.get("limit_window_seconds"), "5小时窗口")
            reset_sec = primary.get("reset_after_seconds")
            if reset_sec is None and primary.get("reset_at"):
                reset_sec = max(0.0, float(primary["reset_at"]) - now)
            bars.append(QuotaBar(label=lbl, remaining_pct=rem, detail=_format_duration(reset_sec)))

        if isinstance(secondary, dict):
            used = float(secondary.get("used_percent", 0) or 0)
            rem = max(0.0, min(100.0, 100.0 - used))
            min_rem = min(min_rem, rem)
            lbl = _window_label(secondary.get("limit_window_seconds"), "7天窗口")
            reset_sec = secondary.get("reset_after_seconds")
            if reset_sec is None and secondary.get("reset_at"):
                reset_sec = max(0.0, float(secondary["reset_at"]) - now)
            bars.append(QuotaBar(label=lbl, remaining_pct=rem, detail=_format_duration(reset_sec)))

        # Optional extra credits info if returned by ChatGPT backend
        credits = data.get("credits") or {}
        extra_sub = ""
        if isinstance(credits, dict) and credits.get("has_credits"):
            bal = credits.get("balance")
            if bal is not None:
                extra_sub = f"额外额度: ${bal}"

        if bars:
            headline = f"剩余 {bars[0].remaining_pct:.0f}%"
            compact = f"{bars[0].remaining_pct:.0f}%"
            if len(bars) >= 2:
                compact = f"{bars[0].remaining_pct:.0f}% / {bars[1].remaining_pct:.0f}%"
        else:
            headline = "可用" if not limit_reached else "已达上限"
            compact = headline

        subtext = extra_sub or (f"{plan_raw} 订阅额度" + (" · 已触发限流" if limit_reached else " · 状态正常"))
        state = "ok"
        if limit_reached or min_rem <= 10:
            state = "error"
        elif min_rem <= 30:
            state = "warn"

        primary_pct = bars[0].remaining_pct if bars else None
        daily_txt, spark = record_and_summarize("codex", primary_pct, is_balance=False)
        tot_tok, in_tok, out_tok = get_codex_today_tokens()
        tokens_txt = f"今日 {format_tokens(tot_tok)} tokens (入 {format_tokens(in_tok)} · 出 {format_tokens(out_tok)})" if tot_tok > 0 else ""
        daily_hist = get_codex_daily_series(30)
        sum_7d = sum(x["value"] for x in daily_hist[-7:])
        sum_30d = sum(x["value"] for x in daily_hist)

        return ProviderStatus(
            key="codex",
            name="Codex (GPT)",
            badge=plan_raw,
            headline=headline,
            subtext=subtext,
            compact_text=compact,
            tokens_text=tokens_txt,
            daily_spend_text=daily_txt,
            sparkline=spark,
            daily_history=daily_hist,
            total_7d_text=f"{format_tokens(sum_7d)} Token",
            total_30d_text=f"{format_tokens(sum_30d)} Token",
            numeric_value=primary_pct,
            is_balance=False,
            bars=bars,
            state=state,
            updated_at=now,
        )
    except Exception as e:
        return ProviderStatus(
            key="codex",
            name="Codex (GPT)",
            badge="PLUS/PRO",
            headline="获取失败",
            subtext=_friendly_error(e),
            compact_text="错误",
            state="error",
            error=str(e),
            updated_at=now,
        )


def _read_win_cred_json(target_names: List[str]) -> Optional[dict]:
    """Read Gemini CLI OAuth JSON from Windows Credential Manager (if stored there)."""
    if sys.platform != "win32":
        return None

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]

    for target in target_names:
        pcred = ctypes.POINTER(CREDENTIALW)()
        if advapi32.CredReadW(target, 1, 0, ctypes.byref(pcred)):
            try:
                cred = pcred.contents
                raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
                for enc in ("utf-8", "utf-16-le"):
                    try:
                        parsed = json.loads(raw.decode(enc).strip("\x00"))
                        if isinstance(parsed, dict):
                            return parsed
                    except Exception:
                        continue
            finally:
                advapi32.CredFree(pcred)
    return None


def _read_gemini_oauth(cfg: AppConfig) -> Tuple[str, Optional[dict]]:
    manual = (cfg.gemini_access_token or "").strip()
    if manual:
        return manual, None

    oauth_path = Path(cfg.gemini_oauth_path).expanduser()
    data = None
    if oauth_path.is_file():
        try:
            with open(oauth_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = None

    # Fallback: newer Gemini CLI stores OAuth creds in Windows Credential Manager
    if not isinstance(data, dict):
        data = _read_win_cred_json([
            "gemini-cli-oauth:main-account",
            "LegacyGeneric:target=gemini-cli-oauth:main-account",
            "gemini-cli-oauth",
        ])
        if isinstance(data, dict) and isinstance(data.get("token"), dict):
            data = data["token"]

    if not isinstance(data, dict):
        return "", None

    try:
        token = (data.get("access_token") or data.get("accessToken") or "").strip()
        expiry_ms = data.get("expiry_date") or data.get("expiresAt")
        if expiry_ms and float(expiry_ms) / 1000.0 < time.time() + 60 and oauth_path.is_file():
            refreshed = _try_refresh_google_token(data, oauth_path)
            if refreshed:
                token = refreshed
        return token, data
    except Exception:
        return "", None


def _try_refresh_google_token(data: dict, oauth_path: Path) -> Optional[str]:
    refresh_token = data.get("refresh_token")
    client_id = data.get("client_id")
    client_secret = data.get("client_secret")
    if not (refresh_token and client_id and client_secret):
        return None
    try:
        r = _http_post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=HTTP_TIMEOUT,
        )
        if r.status_code == 200:
            res = r.json()
            new_token = res.get("access_token")
            if new_token:
                data["access_token"] = new_token
                if res.get("expires_in"):
                    data["expiry_date"] = int((time.time() + float(res["expires_in"])) * 1000)
                try:
                    with open(oauth_path, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=2)
                except Exception:
                    pass
                return new_token
    except Exception:
        pass
    return None


def _resolve_gemini_project(access_token: str, cfg: AppConfig) -> Tuple[str, str]:
    """Returns (project_id, tier_badge)."""
    if cfg.gemini_project_id.strip():
        return cfg.gemini_project_id.strip(), "PRO"

    try:
        r = _http_post(
            "https://cloudcode-pa.googleapis.com/v1internal:loadCodeAssist",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={"metadata": {"ideType": "GEMINI_CLI"}},
            timeout=HTTP_TIMEOUT,
        )
        if r.status_code == 200:
            d = r.json()
            proj = d.get("cloudaicompanionProject") or ""
            tier = ""
            current_tier = d.get("currentTier") or {}
            if isinstance(current_tier, dict):
                tier = str(current_tier.get("name") or current_tier.get("id") or "").strip()
            badge = "PRO" if "pro" in tier.lower() else ("ULTRA" if "ultra" in tier.lower() else (tier[:10].upper() if tier else "CLI"))
            return proj, badge
    except Exception:
        pass
    return "", "PRO"


def _parse_gemini_quota_response(data: dict) -> List[QuotaBar]:
    bars: List[QuotaBar] = []

    # Format A: {"groups": [{"displayName": ..., "buckets": [...]}]}
    groups = data.get("groups")
    if isinstance(groups, list) and groups:
        for grp in groups:
            g_name = grp.get("displayName") or ""
            for b in grp.get("buckets") or []:
                frac = b.get("remainingFraction")
                if frac is None:
                    continue
                rem = max(0.0, min(100.0, float(frac) * 100.0))
                b_name = b.get("displayName") or b.get("window") or b.get("bucketId") or "额度"
                label = f"{g_name} · {b_name}" if g_name and len(groups) > 1 else b_name
                reset_sec = _seconds_until_iso(b.get("resetTime"))
                bars.append(QuotaBar(label=label[:22], remaining_pct=rem, detail=_format_duration(reset_sec)))
        if bars:
            return bars[:4]

    # Format B: {"buckets": [{"modelId": ..., "remainingFraction": ..., "resetTime": ...}]}
    buckets = data.get("buckets")
    if isinstance(buckets, list) and buckets:
        # Group into Pro and Flash buckets (keep lowest remaining fraction per family)
        pro_items = []
        flash_items = []
        other_items = []
        for b in buckets:
            frac = b.get("remainingFraction")
            if frac is None:
                continue
            mid = str(b.get("modelId") or b.get("bucketId") or "gemini").lower()
            rem = max(0.0, min(100.0, float(frac) * 100.0))
            reset_sec = _seconds_until_iso(b.get("resetTime"))
            entry = (mid, rem, reset_sec)
            if "pro" in mid:
                pro_items.append(entry)
            elif "flash" in mid:
                flash_items.append(entry)
            else:
                other_items.append(entry)

        if pro_items:
            pro_items.sort(key=lambda x: x[1])
            _, rem, rsec = pro_items[0]
            bars.append(QuotaBar(label="Gemini Pro", remaining_pct=rem, detail=_format_duration(rsec)))
        if flash_items:
            flash_items.sort(key=lambda x: x[1])
            _, rem, rsec = flash_items[0]
            bars.append(QuotaBar(label="Gemini Flash", remaining_pct=rem, detail=_format_duration(rsec)))
        if not bars and other_items:
            for mid, rem, rsec in other_items[:3]:
                bars.append(QuotaBar(label=mid[:20], remaining_pct=rem, detail=_format_duration(rsec)))

    return bars


def fetch_gemini(cfg: AppConfig) -> ProviderStatus:
    now = time.time()
    access_token, _ = _read_gemini_oauth(cfg)

    if access_token:
        try:
            project_id, badge = _resolve_gemini_project(access_token, cfg)
            payload = {"project": project_id} if project_id else {}
            resp = _http_post(
                "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=HTTP_TIMEOUT,
            )
            if resp.status_code in (401, 403):
                return ProviderStatus(
                    key="gemini",
                    name="Gemini",
                    badge="已过期",
                    headline="OAuth 已过期",
                    subtext="请重新登录 Gemini CLI 或更新 OAuth 令牌",
                    compact_text="已过期",
                    state="error",
                    error=f"HTTP {resp.status_code}",
                    updated_at=now,
                )
            resp.raise_for_status()
            data = resp.json()
            bars = _parse_gemini_quota_response(data)
            if bars:
                min_rem = min(b.remaining_pct for b in bars)
                headline = f"剩余 {bars[0].remaining_pct:.0f}%"
                compact = f"{bars[0].remaining_pct:.0f}%"
                state = "error" if min_rem <= 10 else ("warn" if min_rem <= 30 else "ok")
                return ProviderStatus(
                    key="gemini",
                    name="Gemini",
                    badge=badge,
                    headline=headline,
                    subtext=f"共监控 {len(bars)} 个配额池",
                    compact_text=compact,
                    bars=bars,
                    state=state,
                    updated_at=now,
                )
            return ProviderStatus(
                key="gemini",
                name="Gemini",
                badge=badge,
                headline="额度正常",
                subtext="接口已连接，暂无细分配额桶",
                compact_text="正常",
                state="ok",
                updated_at=now,
            )
        except Exception as e:
            return ProviderStatus(
                key="gemini",
                name="Gemini",
                badge="PRO",
                headline="获取失败",
                subtext=str(e)[:80],
                compact_text="错误",
                state="error",
                error=str(e),
                updated_at=now,
            )

    # Fallback: Gemini API Key check (AI Studio)
    api_key = (cfg.gemini_api_key or "").strip()
    if api_key:
        try:
            r = _http_get(
                f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}&pageSize=5",
                timeout=HTTP_TIMEOUT,
            )
            if r.status_code in (400, 401, 403):
                return ProviderStatus(
                    key="gemini",
                    name="Gemini",
                    badge="API",
                    headline="Key 无效",
                    subtext="Gemini API Key 校验失败",
                    compact_text="Key无效",
                    state="error",
                    updated_at=now,
                )
            r.raise_for_status()
            return ProviderStatus(
                key="gemini",
                name="Gemini",
                badge="API KEY",
                headline="API 可用",
                subtext="API Key 无余额查询接口；查 Pro 额度请配置 OAuth",
                compact_text="可用",
                state="ok",
                updated_at=now,
            )
        except Exception as e:
            return ProviderStatus(
                key="gemini",
                name="Gemini",
                badge="API",
                headline="连接失败",
                subtext=str(e)[:80],
                compact_text="错误",
                state="error",
                updated_at=now,
            )

    return ProviderStatus(
        key="gemini",
        name="Gemini",
        badge="PRO",
        headline="未检测到凭证",
        subtext="运行 gemini 登录生成 oauth_creds.json，或在 ⚙ 中配置",
        compact_text="未配置",
        state="unconfigured",
        updated_at=now,
    )


def _find_agy_exe() -> Optional[str]:
    found = shutil.which("agy")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "agy" / "bin" / "agy.exe"
        if cand.is_file():
            return str(cand)
    return None


def _build_agy_group_status(key: str, name: str, grp: Optional[dict], now: float) -> ProviderStatus:
    if not grp:
        return ProviderStatus(
            key=key,
            name=name,
            badge="反重力",
            headline="暂无数据",
            subtext="未在反重力配额列表中找到该模型组",
            compact_text="--",
            state="idle",
            updated_at=now,
        )

    raw_buckets = grp.get("buckets") or []
    # Put 5h window before weekly window
    def _sort_key(b):
        w = str(b.get("window") or "").lower()
        if "5h" in w:
            return 0
        if "week" in w:
            return 1
        return 2

    bars: List[QuotaBar] = []
    min_rem = 100.0
    for b in sorted(raw_buckets, key=_sort_key):
        frac = b.get("remaining_fraction")
        if frac is None:
            frac = b.get("remainingFraction")
        if frac is None:
            continue
        rem = max(0.0, min(100.0, float(frac) * 100.0))
        min_rem = min(min_rem, rem)
        w = str(b.get("window") or "").lower()
        if "5h" in w:
            lbl = "5小时窗口"
        elif "week" in w:
            lbl = "7天窗口"
        else:
            lbl = str(b.get("name") or b.get("id") or "额度")
        reset_iso = b.get("reset_time") or b.get("resetTime")
        detail = _format_duration(_seconds_until_iso(reset_iso)) if reset_iso else "满额"
        bars.append(QuotaBar(label=lbl, remaining_pct=rem, detail=detail))

    if bars:
        headline = f"剩余 {bars[0].remaining_pct:.0f}%"
        compact = f"{bars[0].remaining_pct:.0f}%"
        if len(bars) >= 2:
            compact = f"{bars[0].remaining_pct:.0f}%/{bars[1].remaining_pct:.0f}%"
    else:
        headline = "可用"
        compact = "可用"

    state = "ok"
    if min_rem <= 10:
        state = "error"
    elif min_rem <= 30:
        state = "warn"

    primary_pct = bars[0].remaining_pct if bars else None
    daily_txt, spark = record_and_summarize(key, primary_pct, is_balance=False)
    agy_tokens = get_antigravity_today_tokens().get(key, (0, 0, 0))
    tot_t, in_t, out_t = agy_tokens
    tokens_txt = f"今日 {format_tokens(tot_t)} tokens (入 {format_tokens(in_t)} · 出 {format_tokens(out_t)})" if tot_t > 0 else "今日 0 tokens (入 0 · 出 0)"
    daily_hist = get_antigravity_daily_series(key, 30)
    sum_7d = sum(x["value"] for x in daily_hist[-7:])
    sum_30d = sum(x["value"] for x in daily_hist)
    sub = "反重力订阅额度 · 状态正常" if state == "ok" else ("反重力额度偏低" if state == "warn" else "反重力额度即将耗尽")
    return ProviderStatus(
        key=key,
        name=name,
        badge="反重力",
        headline=headline,
        subtext=sub,
        compact_text=compact,
        tokens_text=tokens_txt,
        daily_spend_text=daily_txt,
        sparkline=spark,
        daily_history=daily_hist,
        total_7d_text=f"{format_tokens(sum_7d)} Token",
        total_30d_text=f"{format_tokens(sum_30d)} Token",
        numeric_value=primary_pct,
        is_balance=False,
        bars=bars,
        state=state,
        updated_at=now,
    )


def fetch_antigravity(cfg: AppConfig) -> Tuple[ProviderStatus, ProviderStatus]:
    """Fetch Gemini and Claude quotas from Antigravity CLI (`agy usage --json`)."""
    now = time.time()
    agy = _find_agy_exe()
    if agy:
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
            proc = subprocess.run(
                [agy, "usage", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=AGY_TIMEOUT,
                creationflags=creationflags,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                # agy --json outputs a JSON object on stdout
                raw_out = proc.stdout.strip()
                json_start = raw_out.find("{")
                if json_start >= 0:
                    payload = json.loads(raw_out[json_start:])
                    groups = (((payload.get("command") or {}).get("data") or {}).get("groups")) or []
                    if groups:
                        gemini_grp = next((g for g in groups if "gemini" in str(g.get("name", "")).lower()), None)
                        claude_grp = next((g for g in groups if "claude" in str(g.get("name", "")).lower() or "3p" in str(g.get("name", "")).lower()), None)
                        return (
                            _build_agy_group_status("gemini", "Gemini", gemini_grp, now),
                            _build_agy_group_status("claude", "Claude", claude_grp, now),
                        )
        except Exception as e:
            err_msg = _friendly_error(e)
            return (
                ProviderStatus(key="gemini", name="Gemini", badge="反重力", headline="获取失败", subtext=err_msg, compact_text="错误", state="error", error=str(e), updated_at=now),
                ProviderStatus(key="claude", name="Claude", badge="反重力", headline="获取失败", subtext=err_msg, compact_text="错误", state="error", error=str(e), updated_at=now),
            )

    # Fallback if agy CLI is not installed
    gem = fetch_gemini(cfg)
    cla = ProviderStatus(
        key="claude",
        name="Claude",
        badge="反重力",
        headline="需安装 agy",
        subtext="安装 Antigravity CLI 后自动读取反重力 Claude 额度",
        compact_text="未安装",
        state="unconfigured",
        updated_at=now,
    )
    return gem, cla


def fetch_openrouter(cfg: AppConfig) -> ProviderStatus:
    now = time.time()
    api_key = (cfg.openrouter_api_key or "").strip()
    if not api_key:
        return ProviderStatus(
            key="openrouter", name="OpenRouter", badge="USD", headline="未配置 Key",
            subtext="在 ⚙ 设置中填入 OpenRouter API Key", compact_text="未配置",
            state="unconfigured", is_balance=True, currency_symbol="$", updated_at=now,
        )
    try:
        r = _http_get(
            "https://openrouter.ai/api/v1/credits",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=HTTP_TIMEOUT,
        )
        if r.status_code in (401, 403):
            return ProviderStatus(key="openrouter", name="OpenRouter", badge="USD", headline="Key 无效", subtext="OpenRouter 鉴权失败", compact_text="无效", state="error", updated_at=now)
        r.raise_for_status()
        d = (r.json() or {}).get("data") or {}
        total_cr = float(d.get("total_credits", 0) or 0)
        used_cr = float(d.get("total_usage", 0) or 0)
        rem = max(0.0, total_cr - used_cr)
        headline = f"${rem:.2f}"
        daily_txt, spark = record_and_summarize("openrouter", rem, is_balance=True, currency_symbol="$")
        state = "error" if rem <= 0 else ("warn" if rem < 1.0 else "ok")
        return ProviderStatus(
            key="openrouter", name="OpenRouter", badge="USD", headline=headline,
            subtext=f"总额 ${total_cr:.2f} · 已用 ${used_cr:.2f}", compact_text=headline,
            daily_spend_text=daily_txt, sparkline=spark, numeric_value=rem,
            is_balance=True, currency_symbol="$", state=state, updated_at=now,
        )
    except Exception as e:
        return ProviderStatus(key="openrouter", name="OpenRouter", badge="USD", headline="获取失败", subtext=_friendly_error(e), compact_text="错误", state="error", error=str(e), updated_at=now)


def fetch_siliconflow(cfg: AppConfig) -> ProviderStatus:
    now = time.time()
    api_key = (cfg.siliconflow_api_key or "").strip()
    if not api_key:
        return ProviderStatus(
            key="siliconflow", name="硅基流动", badge="CNY", headline="未配置 Key",
            subtext="在 ⚙ 设置中填入 SiliconFlow API Key", compact_text="未配置",
            state="unconfigured", is_balance=True, currency_symbol="¥", updated_at=now,
        )
    try:
        r = _http_get(
            "https://api.siliconflow.cn/v1/user/info",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=HTTP_TIMEOUT,
        )
        if r.status_code in (401, 403):
            return ProviderStatus(key="siliconflow", name="硅基流动", badge="CNY", headline="Key 无效", subtext="SiliconFlow 鉴权失败", compact_text="无效", state="error", updated_at=now)
        r.raise_for_status()
        d = (r.json() or {}).get("data") or {}
        total = float(d.get("totalBalance", d.get("balance", 0)) or 0)
        charge = float(d.get("chargeBalance", 0) or 0)
        grant = float(d.get("balance", 0) or 0)
        headline = f"¥{total:.2f}"
        daily_txt, spark = record_and_summarize("siliconflow", total, is_balance=True, currency_symbol="¥")
        state = "error" if total <= 0 else ("warn" if total < cfg.notify_low_balance_cny else "ok")
        return ProviderStatus(
            key="siliconflow", name="硅基流动", badge="CNY", headline=headline,
            subtext=f"充值 ¥{charge:.2f} · 赠送 ¥{grant:.2f}", compact_text=headline,
            daily_spend_text=daily_txt, sparkline=spark, numeric_value=total,
            is_balance=True, currency_symbol="¥", state=state, updated_at=now,
        )
    except Exception as e:
        return ProviderStatus(key="siliconflow", name="硅基流动", badge="CNY", headline="获取失败", subtext=_friendly_error(e), compact_text="错误", state="error", error=str(e), updated_at=now)


def fetch_oneapi(cfg: AppConfig) -> ProviderStatus:
    now = time.time()
    base = (cfg.oneapi_base_url or "").strip().rstrip("/")
    token = (cfg.oneapi_token or "").strip()
    if not base or not token:
        return ProviderStatus(
            key="oneapi", name="中转站 (OneAPI)", badge="API", headline="未配置",
            subtext="在 ⚙ 设置中填入中转站地址与令牌", compact_text="未配置",
            state="unconfigured", is_balance=True, currency_symbol="$", updated_at=now,
        )
    headers = {"Authorization": f"Bearer {token}"}
    if cfg.oneapi_user_id.strip():
        headers["New-Api-User"] = cfg.oneapi_user_id.strip()
    try:
        # Try OpenAI-compatible billing endpoints supported by One API / New API
        r_sub = _http_get(f"{base}/v1/dashboard/billing/subscription", headers=headers, timeout=HTTP_TIMEOUT)
        if r_sub.status_code == 200:
            sub_data = r_sub.json() or {}
            hard_limit = float(sub_data.get("hard_limit_usd", 0) or 0)
            today = datetime.now()
            start_str = f"{today.year:04d}-01-01"
            end_str = f"{today.year + 1:04d}-01-01"
            r_use = _http_get(
                f"{base}/v1/dashboard/billing/usage?start_date={start_str}&end_date={end_str}",
                headers=headers, timeout=HTTP_TIMEOUT,
            )
            used_usd = float((r_use.json() or {}).get("total_usage", 0) or 0) / 100.0 if r_use.status_code == 200 else 0.0
            rem = max(0.0, hard_limit - used_usd)
            headline = f"${rem:.2f}"
            daily_txt, spark = record_and_summarize("oneapi", rem, is_balance=True, currency_symbol="$")
            state = "error" if rem <= 0 else ("warn" if rem < 1.0 else "ok")
            return ProviderStatus(
                key="oneapi", name="中转站 (OneAPI)", badge="USD", headline=headline,
                subtext=f"总额 ${hard_limit:.2f} · 已用 ${used_usd:.2f}", compact_text=headline,
                daily_spend_text=daily_txt, sparkline=spark, numeric_value=rem,
                is_balance=True, currency_symbol="$", state=state, updated_at=now,
            )
        r_sub.raise_for_status()
    except Exception as e:
        return ProviderStatus(key="oneapi", name="中转站 (OneAPI)", badge="API", headline="获取失败", subtext=_friendly_error(e), compact_text="错误", state="error", error=str(e), updated_at=now)
    return ProviderStatus(key="oneapi", name="中转站 (OneAPI)", badge="API", headline="获取失败", subtext="接口格式不兼容", compact_text="错误", state="error", updated_at=now)


def fetch_extra_account(acct: dict, base_cfg: AppConfig) -> ProviderStatus:
    """Fetch a user-defined additional account (DeepSeek / OpenRouter / SiliconFlow / OneAPI)."""
    acct_id = str(acct.get("id") or "custom").strip()
    label = str(acct.get("label") or "自定义账号").strip()
    ptype = str(acct.get("provider_type") or "deepseek").strip().lower()
    api_key = str(acct.get("api_key") or "").strip()
    base_url = str(acct.get("base_url") or "").strip()
    user_id = str(acct.get("user_id") or "").strip()

    temp = AppConfig(
        deepseek_api_key=api_key if ptype == "deepseek" else "",
        openrouter_api_key=api_key if ptype == "openrouter" else "",
        siliconflow_api_key=api_key if ptype == "siliconflow" else "",
        oneapi_base_url=base_url if ptype == "oneapi" else "",
        oneapi_token=api_key if ptype == "oneapi" else "",
        oneapi_user_id=user_id if ptype == "oneapi" else "",
        notify_low_balance_cny=base_cfg.notify_low_balance_cny,
    )
    if ptype == "openrouter":
        st = fetch_openrouter(temp)
    elif ptype == "siliconflow":
        st = fetch_siliconflow(temp)
    elif ptype == "oneapi":
        st = fetch_oneapi(temp)
    else:
        st = fetch_deepseek(temp)

    custom_key = f"extra_{acct_id}"
    st.key = custom_key
    st.name = label
    if st.numeric_value is not None and st.is_balance:
        daily_txt, spark = record_and_summarize(custom_key, st.numeric_value, is_balance=True, currency_symbol=st.currency_symbol)
        hist = get_balance_daily_series(custom_key, st.currency_symbol, 30)
        st.daily_spend_text = daily_txt
        st.sparkline = spark
        st.daily_history = hist
        st.total_7d_text = f"{st.currency_symbol}{sum(x['value'] for x in hist[-7:]):.2f}"
        st.total_30d_text = f"{st.currency_symbol}{sum(x['value'] for x in hist):.2f}"
    return st


def fetch_enabled(cfg: AppConfig) -> List[ProviderStatus]:
    import concurrent.futures

    enabled = list(cfg.enabled_providers)
    extras = [a for a in (cfg.extra_accounts or []) if isinstance(a, dict) and a.get("id")]
    need_agy = any(k in enabled for k in ("gemini", "claude"))
    results_map = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = {}
        if "deepseek" in enabled:
            futs["deepseek"] = pool.submit(fetch_deepseek, cfg)
        if "codex" in enabled:
            futs["codex"] = pool.submit(fetch_codex, cfg)
        if need_agy:
            futs["_agy"] = pool.submit(fetch_antigravity, cfg)
        if "openrouter" in enabled:
            futs["openrouter"] = pool.submit(fetch_openrouter, cfg)
        if "siliconflow" in enabled:
            futs["siliconflow"] = pool.submit(fetch_siliconflow, cfg)
        if "oneapi" in enabled:
            futs["oneapi"] = pool.submit(fetch_oneapi, cfg)
        for acct in extras:
            ek = f"extra_{acct['id']}"
            futs[ek] = pool.submit(fetch_extra_account, acct, cfg)

        for k, fut in futs.items():
            res = fut.result()
            if k == "_agy":
                gem, cla = res
                results_map["gemini"] = gem
                results_map["claude"] = cla
            else:
                results_map[k] = res

    ordered = [results_map[k] for k in enabled if k in results_map]
    for acct in extras:
        ek = f"extra_{acct['id']}"
        if ek in results_map:
            ordered.append(results_map[ek])
    return ordered


def fetch_all(cfg: AppConfig) -> List[ProviderStatus]:
    return fetch_enabled(cfg)
