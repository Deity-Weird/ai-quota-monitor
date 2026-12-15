"""Local usage history, sparkline points, and real/estimated token consumption."""

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
HISTORY_FILE = APP_DIR / "history.json"


def format_tokens(count: float) -> str:
    n = max(0.0, float(count))
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return f"{int(n)}"


def get_codex_today_tokens() -> Tuple[int, int, int]:
    """Scan today's ~/.codex/sessions/YYYY/MM/DD/*.jsonl for real token usage.

    Returns (total_tokens, input_tokens, output_tokens).
    """
    now = datetime.now()
    day_dir = Path.home() / ".codex" / "sessions" / f"{now.year:04d}" / f"{now.month:02d}" / f"{now.day:02d}"
    if not day_dir.is_dir():
        return 0, 0, 0

    total_all = 0
    input_all = 0
    output_all = 0

    for fp in day_dir.glob("*.jsonl"):
        last_usage = None
        try:
            # Read file in reverse chunks or line-by-line (session files are typically a few MB)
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

    return total_all, input_all, output_all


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
    # Keep last 7 days only
    if len(days) > 7:
        for old_k in sorted(days.keys())[:-7]:
            days.pop(old_k, None)

    day_rec = days.setdefault(today, {})
    prov_day = day_rec.setdefault(key, {"start": numeric_value, "min": numeric_value, "max": numeric_value, "spent": 0.0, "last": numeric_value})

    prev_val = float(prov_day.get("last", numeric_value))
    # Accumulate positive consumption (decreases in balance or quota %)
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
