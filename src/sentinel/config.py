from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

DEFAULT_EVM_RPCS: dict[str, str] = {
    "ethereum": "https://eth.drpc.org",
    "arbitrum": "https://arb1.arbitrum.io/rpc",
    "base": "https://mainnet.base.org",
    "optimism": "https://mainnet.optimism.io",
    "polygon": "https://polygon.drpc.org",
    "bsc": "https://bsc-dataseed.binance.org",
    "avalanche": "https://api.avax.network/ext/bc/C/rpc",
    "blast": "https://rpc.blast.io",
    "scroll": "https://rpc.scroll.io",
    "linea": "https://rpc.linea.build",
    "gnosis": "https://rpc.gnosischain.com",
}


class PollingConfig(BaseModel):
    immunefi_interval_sec: int = 75
    jitter_sec: int = 15
    reconcile_interval_sec: int = 21600
    github_interval_sec: int = 600
    github_batch_size: int = 30
    evm_interval_sec: int = 900
    missing_confirmations_before_remove: int = 2


class PlanesConfig(BaseModel):
    immunefi_rsc: bool = True
    github_watcher: bool = True
    evm_proxy_watcher: bool = True


class FilterConfig(BaseModel):
    program_types: list[str] = Field(
        default_factory=lambda: ["Smart Contract", "Blockchain/DLT"]
    )
    include_competitions: bool = True
    languages: list[str] = Field(default_factory=list)
    min_max_bounty: float = 0.0
    watchlist_slugs: list[str] = Field(default_factory=list)
    ignore_slugs: list[str] = Field(default_factory=list)


class NotificationConfig(BaseModel):
    discord_webhook_url: str = ""
    discord_webhook_p0: str = ""
    discord_webhook_p1: str = ""
    discord_webhook_p2: str = ""
    discord_webhook_health: str = ""
    discord_role_mention_p0: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    slack_webhook_url: str = ""
    custom_webhook_url: str = ""
    healthcheck_ping_url: str = ""
    include_p3_alerts: bool = False


class SentinelConfig(BaseModel):
    database_path: str = "data/sentinel.db"
    github_token: str = ""
    http_bind_port: int | None = None
    tick_secret: str = ""
    polling: PollingConfig = Field(default_factory=PollingConfig)
    planes: PlanesConfig = Field(default_factory=PlanesConfig)
    filters: FilterConfig = Field(default_factory=FilterConfig)
    notifications: NotificationConfig = Field(default_factory=NotificationConfig)
    evm_rpcs: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_EVM_RPCS))


def _load_dotenv_file(dotenv_path: Path) -> None:
    """Load simple KEY=VALUE lines from .env without overriding real environment variables."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


def load_config(config_path: str | Path | None = None) -> SentinelConfig:
    """Load SentinelConfig from YAML and environment variables."""
    _load_dotenv_file(Path(".env"))

    chosen_path: Path | None = None
    if config_path is not None:
        chosen_path = Path(config_path)
    elif os.environ.get("SENTINEL_CONFIG"):
        chosen_path = Path(os.environ["SENTINEL_CONFIG"])
    elif Path("config.yaml").is_file():
        chosen_path = Path("config.yaml")

    raw_data: dict[str, Any] = {}
    if chosen_path is not None and chosen_path.is_file():
        loaded = yaml.safe_load(chosen_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_data = loaded

    merged_rpcs = dict(DEFAULT_EVM_RPCS)
    if isinstance(raw_data.get("evm_rpcs"), dict):
        for k, v in raw_data["evm_rpcs"].items():
            if v:
                merged_rpcs[str(k).lower()] = str(v)

    for chain in list(merged_rpcs.keys()):
        env_val = os.environ.get(f"RPC_{chain.upper()}", "").strip()
        if env_val:
            merged_rpcs[chain] = env_val
    raw_data["evm_rpcs"] = merged_rpcs

    cfg = SentinelConfig.model_validate(raw_data)

    if db_env := os.environ.get("DATABASE_PATH", "").strip():
        cfg.database_path = db_env
    if gh_env := os.environ.get("GITHUB_TOKEN", "").strip():
        cfg.github_token = gh_env
    if port_env := os.environ.get("HTTP_BIND_PORT", "").strip():
        cfg.http_bind_port = int(port_env)
    if tick_env := os.environ.get("TICK_SECRET", "").strip():
        cfg.tick_secret = tick_env

    notif_env_map = {
        "DISCORD_WEBHOOK_URL": "discord_webhook_url",
        "DISCORD_WEBHOOK_P0": "discord_webhook_p0",
        "DISCORD_WEBHOOK_P1": "discord_webhook_p1",
        "DISCORD_WEBHOOK_P2": "discord_webhook_p2",
        "DISCORD_WEBHOOK_HEALTH": "discord_webhook_health",
        "DISCORD_ROLE_MENTION_P0": "discord_role_mention_p0",
        "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
        "TELEGRAM_CHAT_ID": "telegram_chat_id",
        "SLACK_WEBHOOK_URL": "slack_webhook_url",
        "CUSTOM_WEBHOOK_URL": "custom_webhook_url",
        "HEALTHCHECK_PING_URL": "healthcheck_ping_url",
    }
    for env_key, attr in notif_env_map.items():
        if val := os.environ.get(env_key, "").strip():
            setattr(cfg.notifications, attr, val)

    return cfg
