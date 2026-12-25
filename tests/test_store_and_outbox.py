from __future__ import annotations

import httpx
import pytest
import respx

from sentinel.config import NotificationConfig
from sentinel.engine.differ import diff_programs
from sentinel.http_client import SentinelHttpClient
from sentinel.ingest.targets import extract_program_targets
from sentinel.notify.formatters import format_discord_payload, format_telegram_html
from sentinel.notify.outbox_worker import drain_outbox
from sentinel.store.sqlite_wal import SentinelStore


@pytest.mark.asyncio
async def test_sqlite_wal_revision_history_and_outbox_idempotency(
    tmp_path, sample_snapshot
) -> None:
    db_path = tmp_path / "sentinel.db"
    with SentinelStore(db_path) as store:
        gt, et = extract_program_targets(sample_snapshot)
        store.commit_program_update(sample_snapshot, [], gt, et, enqueue_alerts=False)

        v2 = sample_snapshot.model_copy(deep=True)
        v2.max_bounty = 500000.0
        events = diff_programs(sample_snapshot, v2)
        assert len(events) == 1

        # Enqueue same event twice: dedupe_key prevents duplicates
        inserted_1 = store.commit_program_update(v2, events, gt, et, enqueue_alerts=True)
        inserted_2 = store.enqueue_events(events)
        assert inserted_1 == 1
        assert inserted_2 == 0

        old_rev, new_rev = store.get_last_two_revisions("sbtc")
        assert old_rev is not None and new_rev is not None
        assert old_rev.max_bounty == 250000.0
        assert new_rev.max_bounty == 500000.0

        cfg = NotificationConfig(discord_webhook_url="https://discord.example/webhook")
        with respx.mock() as mock:
            mock.post("https://discord.example/webhook").mock(return_value=httpx.Response(204))
            async with SentinelHttpClient() as client:
                delivered, failed = await drain_outbox(store, client, cfg)

        assert delivered == 1
        assert failed == 0
        stats = store.get_stats()
        assert stats["pending_outbox"] == 0
        assert stats["delivered_outbox"] == 1


def test_formatter_truncation_limits(sample_snapshot) -> None:
    v2 = sample_snapshot.model_copy(deep=True)
    v2.known_issues = "\n".join(f"- Issue {i} " + ("x" * 120) for i in range(80))
    events = diff_programs(sample_snapshot, v2)
    ev = events[0]

    discord_payload = format_discord_payload(ev, role_mention_p0="@here")
    embed = discord_payload["embeds"][0]
    assert len(embed["description"]) <= 4096
    assert len(embed["title"]) <= 256

    tg_html = format_telegram_html(ev)
    assert len(tg_html) <= 4096
