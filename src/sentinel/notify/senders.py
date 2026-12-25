from __future__ import annotations

import asyncio

from sentinel.config import NotificationConfig
from sentinel.http_client import SentinelHttpClient
from sentinel.models import ChangeEvent, EventType, Priority
from sentinel.notify.formatters import (
    format_discord_payload,
    format_slack_payload,
    format_telegram_html,
)


class DeliveryError(RuntimeError):
    """Raised when one or more configured notification channels fail."""


def _pick_discord_webhook(event: ChangeEvent, cfg: NotificationConfig) -> str:
    if event.event_type == EventType.SYSTEM_HEALTH and cfg.discord_webhook_health:
        return cfg.discord_webhook_health
    tier_map = {
        Priority.P0: cfg.discord_webhook_p0,
        Priority.P1: cfg.discord_webhook_p1,
        Priority.P2: cfg.discord_webhook_p2,
    }
    return tier_map.get(event.priority) or cfg.discord_webhook_url


def has_any_notifier_configured(cfg: NotificationConfig) -> bool:
    return any(
        [
            cfg.discord_webhook_url,
            cfg.discord_webhook_p0,
            cfg.discord_webhook_p1,
            cfg.discord_webhook_p2,
            cfg.discord_webhook_health,
            cfg.telegram_bot_token and cfg.telegram_chat_id,
            cfg.slack_webhook_url,
            cfg.custom_webhook_url,
        ]
    )


async def send_event(
    client: SentinelHttpClient, event: ChangeEvent, cfg: NotificationConfig
) -> None:
    """Deliver a ChangeEvent to all configured notification channels."""
    errors: list[str] = []

    discord_url = _pick_discord_webhook(event, cfg)
    if discord_url:
        payload = format_discord_payload(
            event, role_mention_p0=cfg.discord_role_mention_p0
        )
        resp = await client.post(discord_url, json_body=payload)
        if resp.status_code == 429:
            retry_after = float((resp.json() or {}).get("retry_after", 2.0))
            await asyncio.sleep(min(retry_after, 15.0))
            resp = await client.post(discord_url, json_body=payload)
        if resp.status_code >= 300:
            errors.append(f"discord:{resp.status_code}:{resp.text[:200]}")

    if cfg.telegram_bot_token and cfg.telegram_chat_id:
        tg_url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage"
        tg_body = {
            "chat_id": cfg.telegram_chat_id,
            "text": format_telegram_html(event),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        resp = await client.post(tg_url, json_body=tg_body)
        if resp.status_code == 429:
            params = (resp.json() or {}).get("parameters") or {}
            retry_after = float(params.get("retry_after", 2.0))
            await asyncio.sleep(min(retry_after, 15.0))
            resp = await client.post(tg_url, json_body=tg_body)
        if resp.status_code >= 300:
            errors.append(f"telegram:{resp.status_code}:{resp.text[:200]}")

    if cfg.slack_webhook_url:
        resp = await client.post(cfg.slack_webhook_url, json_body=format_slack_payload(event))
        if resp.status_code >= 300:
            errors.append(f"slack:{resp.status_code}:{resp.text[:200]}")

    if cfg.custom_webhook_url:
        resp = await client.post(
            cfg.custom_webhook_url, json_body=event.model_dump(mode="json")
        )
        if resp.status_code >= 300:
            errors.append(f"webhook:{resp.status_code}:{resp.text[:200]}")

    if errors:
        raise DeliveryError("; ".join(errors))
