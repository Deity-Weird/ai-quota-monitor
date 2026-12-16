"""Local 30-day usage history, real Codex/Antigravity daily token charts, and spend tracking."""

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
HISTORY_FILE = APP_DIR / "history.json"

# In-memory cache for completed past days so we never re-parse old JSONL logs repeatedly
_CODEX_DAY_CACHE: Dict[str, Tuple[int, int, int]] = {}
_AGY_CACHE_TS: float = 0.0
_AGY_DAILY_CACHE: Dict[str, Dict[str, Tuple[int, int, int]]] = {}  # date_str -> {'gemini': (...), 'claude': (...)}


def format_tokens(count: float) -> str:
    n = max(0.0, float(count))
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return f"{int(n)}"


def _scan_codex_day(day_date: datetime.date) -> Tuple[int, int, int]:
    """Scan ~/.codex/sessions/YYYY/MM/DD/*.jsonl for a specific date."""
    day_key = day_date.strftime("%Y-%m-%d")
    today_key = datetime.now().strftime("%Y-%m-%d")
    if day_key != today_key and day_key in _CODEX_DAY_CACHE:
        return _CODEX_DAY_CACHE[day_key]

    day_dir = Path.home() / ".codex" / "sessions" / f"{day_date.year:04d}" / f"{day_date.month:02d}" / f"{day_date.day:02d}"
    if not day_dir.is_dir():
        if day_key != today_key:
            _CODEX_DAY_CACHE[day_key] = (0, 0, 0)
        return 0, 0, 0

    total_all = 0
    input_all = 0
    output_all = 0

    for fp in day_dir.glob("*.jsonl"):
        last_usage = None
        try:
            with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if '"token_count"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                        p = d.get("payload") or {}
                        if p.get("type") == "token_count":
                            info = p.get("info") or {}
                            ttu = info.get("total_token_usage")
                            if isinstance(ttu, dict):
                                last_usage = ttu
                    except Exception:
                        continue
        except Exception:
            continue

        if last_usage:
            total_all += int(last_usage.get("total_tokens") or 0)
            input_all += int(last_usage.get("input_tokens") or 0)
            output_all += int(last_usage.get("output_tokens") or 0)

    res = (total_all, input_all, output_all)
    if day_key != today_key:
        _CODEX_DAY_CACHE[day_key] = res
    return res


def get_codex_today_tokens() -> Tuple[int, int, int]:
    return _scan_codex_day(datetime.now().date())


def get_codex_daily_series(days: int = 30) -> List[dict]:
    """Return last `days` entries: [{date, label, value, text}]."""
    today = datetime.now().date()
    out = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        tot, _, _ = _scan_codex_day(d)
        out.append({
            "date": d.strftime("%Y-%m-%d"),
            "label": "今天" if i == 0 else d.strftime("%m/%d"),
            "value": tot,
            "text": f"{format_tokens(tot)} Token",
        })
    return out


def _refresh_antigravity_30d_cache() -> None:
    global _AGY_CACHE_TS, _AGY_DAILY_CACHE
    now_ts = time.time()
    if _AGY_DAILY_CACHE and (now_ts - _AGY_CACHE_TS) < 25.0:
        return

    brain_dir = Path.home() / ".gemini" / "antigravity" / "brain"
    daily: Dict[str, Dict[str, List[int]]] = {}
    if brain_dir.is_dir():
        cutoff_date = (datetime.now() - timedelta(days=31)).date()
        cutoff_ts = now_ts - 32 * 86400
        for fp in brain_dir.glob("*/.system_generated/logs/transcript.jsonl"):
            try:
                if fp.stat().st_mtime < cutoff_ts:
                    continue
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if '"input_tokens"' not in line:
                            continue
                        try:
                            d = json.loads(line)
                        except Exception:
                            continue
                        ts_str = str(d.get("created_at") or "").strip()
                        if not ts_str:
                            continue
                        try:
                            s = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
                            dt = datetime.fromisoformat(s)
                            if dt.tzinfo is None:
                                dt = dt.replace(tzinfo=timezone.utc)
                            local_d = dt.astimezone().date()
                            if local_d < cutoff_date:
                                continue
                            day_k = local_d.strftime("%Y-%m-%d")
                        except Exception:
                            continue

                        model = str(d.get("model") or "").lower()
                        in_tok = int(d.get("input_tokens") or 0) + int(d.get("cache_read_tokens") or 0)
                        out_tok = int(d.get("output_tokens") or 0)
                        tot_tok = in_tok + out_tok
                        if tot_tok <= 0:
                            continue

                        fam = "claude" if "claude" in model else ("gemini" if "gemini" in model else "")
                        if not fam:
                            continue
                        day_rec = daily.setdefault(day_k, {"gemini": [0, 0, 0], "claude": [0, 0, 0]})
                        b = day_rec[fam]
                        b[0] += tot_tok
                        b[1] += in_tok
                        b[2] += out_tok
            except Exception:
                continue

    _AGY_DAILY_CACHE = {
        day_k: {fam: (v[0], v[1], v[2]) for fam, v in fam_map.items()}
        for day_k, fam_map in daily.items()
    }
    _AGY_CACHE_TS = now_ts


def get_antigravity_today_tokens() -> Dict[str, Tuple[int, int, int]]:
    _refresh_antigravity_30d_cache()
    today_k = datetime.now().strftime("%Y-%m-%d")
    day_rec = _AGY_DAILY_CACHE.get(today_k) or {}
    return {
        "gemini": day_rec.get("gemini", (0, 0, 0)),
        "claude": day_rec.get("claude", (0, 0, 0)),
    }


def get_antigravity_daily_series(family: str, days: int = 30) -> List[dict]:
    _refresh_antigravity_30d_cache()
    today = datetime.now().date()
    out = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        day_k = d.strftime("%Y-%m-%d")
        tot = (_AGY_DAILY_CACHE.get(day_k) or {}).get(family, (0, 0, 0))[0]
        out.append({
            "date": day_k,
            "label": "今天" if i == 0 else d.strftime("%m/%d"),
            "value": tot,
            "text": f"{format_tokens(tot)} Token",
        })
    return out


def _load_history() -> dict:
    if HISTORY_FILE.is_file():
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"days": {}, "series": {}}


def _save_history(data: dict) -> None:
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def get_balance_daily_series(key: str, currency_symbol: str = "¥", days: int = 30) -> List[dict]:
    hist = _load_history()
    days_map: Dict[str, dict] = hist.get("days") or {}
    today = datetime.now().date()
    out = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        day_k = d.strftime("%Y-%m-%d")
        spent = float(((days_map.get(day_k) or {}).get(key) or {}).get("spent", 0.0))
        out.append({
            "date": day_k,
            "label": "今天" if i == 0 else d.strftime("%m/%d"),
            "value": round(spent, 4),
            "text": f"{currency_symbol}{spent:.2f}",
        })
    return out


def record_and_summarize(
    key: str,
    numeric_value: Optional[float],
    is_balance: bool = False,
    currency_symbol: str = "¥",
) -> Tuple[str, List[float]]:
    """Record current numeric reading (balance or quota %) and return (daily_delta_text, sparkline)."""
    if numeric_value is None:
        return "", []

    hist = _load_history()
    today = datetime.now().strftime("%Y-%m-%d")
    days: Dict[str, dict] = hist.setdefault("days", {})
    # Keep last 35 days for 30-day history chart
    if len(days) > 35:
        for old_k in sorted(days.keys())[:-35]:
            days.pop(old_k, None)

    day_rec = days.setdefault(today, {})
    prov_day = day_rec.setdefault(
        key,
        {"start": numeric_value, "min": numeric_value, "max": numeric_value, "spent": 0.0, "last": numeric_value},
    )

    prev_val = float(prov_day.get("last", numeric_value))
    if numeric_value < prev_val:
        prov_day["spent"] = float(prov_day.get("spent", 0.0)) + (prev_val - numeric_value)
    prov_day["last"] = numeric_value
    prov_day["min"] = min(float(prov_day.get("min", numeric_value)), numeric_value)
    prov_day["max"] = max(float(prov_day.get("max", numeric_value)), numeric_value)

    series_map: Dict[str, list] = hist.setdefault("series", {})
    pts: List[float] = series_map.setdefault(key, [])
    if not pts or abs(pts[-1] - numeric_value) > 0.001 or len(pts) < 2:
        pts.append(round(float(numeric_value), 3))
    if len(pts) > 24:
        pts = pts[-24:]
    series_map[key] = pts

    _save_history(hist)

    spent = float(prov_day.get("spent", 0.0))
    if is_balance:
        if spent >= 0.01:
            return f"今日消耗 {currency_symbol}{spent:.2f}", pts
        return "今日暂无消耗", pts
    else:
        if spent >= 1.0:
            return f"今日消耗 {spent:.0f}%", pts
        return "", pts
