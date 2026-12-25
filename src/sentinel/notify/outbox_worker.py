from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sentinel.config import NotificationConfig
from sentinel.http_client import SentinelHttpClient
from sentinel.notify.senders import DeliveryError, has_any_notifier_configured, send_event
from sentinel.store.sqlite_wal import SentinelStore


async def drain_outbox(
    store: SentinelStore,
    client: SentinelHttpClient,
    cfg: NotificationConfig,
    *,
    batch_limit: int = 25,
) -> tuple[int, int]:
    """Drain due outbox alerts. Returns (delivered_count, failed_count)."""
    if not has_any_notifier_configured(cfg):
        return 0, 0

    due = store.fetch_due_outbox(limit=batch_limit)
    delivered = 0
    failed = 0

    for row_id, event, attempts in due:
        try:
            await send_event(client, event, cfg)
            store.mark_outbox_delivered(row_id)
            delivered += 1
            await asyncio.sleep(0.35)
        except (DeliveryError, Exception) as exc:
            next_attempts = attempts + 1
            backoff_sec = min(3600, 5 * (2**attempts))
            next_iso = (
                datetime.now(timezone.utc) + timedelta(seconds=backoff_sec)
            ).isoformat()
            store.mark_outbox_failed(row_id, next_attempts, next_iso, str(exc))
            failed += 1

    return delivered, failed


async def ping_healthcheck(client: SentinelHttpClient, ping_url: str) -> None:
    if not ping_url:
        return
    try:
        await client.get(ping_url, max_retries=1)
    except Exception:
        pass
