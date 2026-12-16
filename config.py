import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"

ALL_PROVIDER_KEYS = [
    "deepseek",
    "codex",
    "gemini",
    "claude",
    "openrouter",
    "siliconflow",
    "oneapi",
]

DEFAULT_ENABLED_PROVIDERS = ["deepseek", "codex", "gemini", "claude"]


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
    # Extra API providers
    openrouter_api_key: str = ""
    siliconflow_api_key: str = ""
    oneapi_base_url: str = ""
    oneapi_token: str = ""
    oneapi_user_id: str = ""
    # Display & card ordering
    enabled_providers: List[str] = field(default_factory=lambda: list(DEFAULT_ENABLED_PROVIDERS))
    # Additional custom accounts/keys: [{id, label, provider_type, api_key, base_url, user_id}]
    extra_accounts: List[dict] = field(default_factory=list)
    refresh_interval_sec: int = 60
    always_on_top: bool = True
    auto_hide_by_foreground: bool = True
    edge_auto_hide: bool = True
    click_through: bool = False
    theme: str = "light"  # "light" (CC Switch style) | "dark"
    opacity: float = 0.98
    compact_mode: bool = False
    window_x: int = -1
    window_y: int = -1
    # Notifications
    notify_enabled: bool = True
    notify_low_balance_cny: float = 5.0
    notify_low_quota_pct: int = 15
    # Proxy Traffic Monitor (Clash Party / Mihomo)
    traffic_monitor_enabled: bool = True
    clash_controller_url: str = ""
    clash_controller_secret: str = ""

    def __post_init__(self):
        if not self.codex_auth_path:
            self.codex_auth_path = _default_codex_auth_path()
        if not self.gemini_oauth_path:
            self.gemini_oauth_path = _default_gemini_oauth_path()
        if not self.deepseek_api_key:
            self.deepseek_api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not self.gemini_api_key:
            self.gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not self.openrouter_api_key:
            self.openrouter_api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not self.siliconflow_api_key:
            self.siliconflow_api_key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
        if not isinstance(self.enabled_providers, list) or not self.enabled_providers:
            self.enabled_providers = list(DEFAULT_ENABLED_PROVIDERS)
        else:
            self.enabled_providers = [k for k in self.enabled_providers if k in ALL_PROVIDER_KEYS]
            if not self.enabled_providers:
                self.enabled_providers = list(DEFAULT_ENABLED_PROVIDERS)
        self.refresh_interval_sec = max(15, int(self.refresh_interval_sec or 60))
        self.opacity = max(0.45, min(1.0, float(self.opacity or 0.96)))
        self.notify_low_balance_cny = max(0.0, float(self.notify_low_balance_cny if self.notify_low_balance_cny is not None else 5.0))
        self.notify_low_quota_pct = max(1, min(90, int(self.notify_low_quota_pct or 15)))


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
