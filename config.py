import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"


def _default_codex_auth_path() -> str:
    return str(Path.home() / ".codex" / "auth.json")


def _default_gemini_oauth_path() -> str:
    return str(Path.home() / ".gemini" / "oauth_creds.json")


@dataclass
class AppConfig:
    deepseek_api_key: str = ""
    codex_auth_path: str = ""
    codex_access_token: str = ""
    codex_account_id: str = ""
    gemini_oauth_path: str = ""
    gemini_access_token: str = ""
    gemini_project_id: str = ""
    gemini_api_key: str = ""
    refresh_interval_sec: int = 60
    always_on_top: bool = True
    auto_hide_by_foreground: bool = True
    edge_auto_hide: bool = True
    opacity: float = 0.96
    compact_mode: bool = False
    window_x: int = -1
    window_y: int = -1

    def __post_init__(self):
        if not self.codex_auth_path:
            self.codex_auth_path = _default_codex_auth_path()
        if not self.gemini_oauth_path:
            self.gemini_oauth_path = _default_gemini_oauth_path()
        if not self.deepseek_api_key:
            self.deepseek_api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not self.gemini_api_key:
            self.gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.refresh_interval_sec = max(15, int(self.refresh_interval_sec or 60))
        self.opacity = max(0.45, min(1.0, float(self.opacity or 0.96)))


def load_config() -> AppConfig:
    if CONFIG_FILE.is_file():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                valid_fields = {k for k in AppConfig.__dataclass_fields__}
                filtered = {k: v for k, v in raw.items() if k in valid_fields}
                return AppConfig(**filtered)
        except Exception:
            pass
    return AppConfig()


def save_config(cfg: AppConfig) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(asdict(cfg), f, ensure_ascii=False, indent=2)
