from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime, timezone

from sentinel.config import load_config
from sentinel.engine.differ import diff_programs
from sentinel.http_client import SentinelHttpClient
from sentinel.ingest.immunefi_rsc import fetch_program_detail_rsc
from sentinel.models import ChangeEvent, EventType, Priority, make_dedupe_key
from sentinel.notify.formatters import format_terminal_text
from sentinel.notify.outbox_worker import drain_outbox
from sentinel.notify.senders import has_any_notifier_configured, send_event
from sentinel.runner import (
    run_daemon,
    run_evm_tick,
    run_github_tick,
    run_immunefi_tick,
    seed_baseline,
)
from sentinel.store.sqlite_wal import SentinelStore


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def _cmd_seed(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    with SentinelStore(cfg.database_path) as store:
        res = await seed_baseline(store, cfg, fast=args.fast, limit=args.limit)
        print(json.dumps(res, indent=2))
    return 0


async def _cmd_check_once(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    with SentinelStore(cfg.database_path) as store:
        async with SentinelHttpClient() as client:
            rep = await run_immunefi_tick(
                store, cfg, client=client, dry_run=args.dry_run
            )
            all_events = list(rep.events)
            if cfg.planes.github_watcher:
                all_events.extend(
                    await run_github_tick(store, cfg, client=client, dry_run=args.dry_run)
                )
            if cfg.planes.evm_proxy_watcher:
                all_events.extend(
                    await run_evm_tick(store, cfg, client=client, dry_run=args.dry_run)
                )

            if args.print_alerts or args.dry_run:
                for ev in all_events:
                    print(format_terminal_text(ev))
                    print("-" * 60)

            if not args.dry_run:
                delivered, failed = await drain_outbox(store, client, cfg.notifications)
                print(
                    f"Checked={rep.checked_index} Fetched={rep.fetched_details} "
                    f"Events={len(all_events)} Delivered={delivered} Failed={failed}"
                )
            else:
                print(
                    f"[DRY-RUN] Checked={rep.checked_index} Fetched={rep.fetched_details} "
                    f"Events={len(all_events)}"
                )
    return 0


async def _cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    with SentinelStore(cfg.database_path) as store:
        await run_daemon(store, cfg)
    return 0


async def _cmd_test_alert(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if not has_any_notifier_configured(cfg.notifications):
        print(
            "No notification webhooks/tokens configured in .env or config.yaml.",
            file=sys.stderr,
        )
        return 1

    prio = Priority(args.priority)
    ev = ChangeEvent(
        dedupe_key=make_dedupe_key("_test", EventType.SYSTEM_HEALTH, args.priority),
        priority=prio,
        event_type=EventType.CODEBASE_ADDED,
        slug="test-protocol",
        project="Test Protocol",
        program_url="https://immunefi.com/bug-bounty/",
        title=f"[{prio.value}] [TEST ALERT] Test Protocol — New Codebase Added",
        summary="+ `https://github.com/example/contracts-v2` (Verification test alert)",
        diff_text="@@ -1,2 +1,3 @@\n- https://github.com/example/contracts-v1\n+ https://github.com/example/contracts-v2",
        links=[("Scope", "https://immunefi.com/bug-bounty/")],
        roi_badges=["💰 Max: $250,000", "⚡ Primacy of Impact", "🪪 No KYC", "💻 Solidity"],
    )
    async with SentinelHttpClient() as client:
        await send_event(client, ev, cfg.notifications)
    print(f"Sent {prio.value} test alert successfully.")
    return 0


async def _cmd_diff(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    with SentinelStore(cfg.database_path) as store:
        if args.live:
            old_snap = store.get_program(args.slug)
            if old_snap is None:
                print(f"Slug '{args.slug}' not found in local baseline.", file=sys.stderr)
                return 1
            async with SentinelHttpClient() as client:
                new_snap = await fetch_program_detail_rsc(
                    client, args.slug, kind=old_snap.kind
                )
        else:
            old_snap, new_snap = store.get_last_two_revisions(args.slug)
            if new_snap is None:
                print(f"No stored revisions for '{args.slug}'.", file=sys.stderr)
                return 1

        events = diff_programs(old_snap, new_snap)
        if not events:
            print(f"No semantic differences found for '{args.slug}'.")
            return 0
        for ev in events:
            print(format_terminal_text(ev))
            print("-" * 60)
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    with SentinelStore(cfg.database_path) as store:
        print(json.dumps(store.get_stats(), indent=2))
    return 0


def _cmd_healthcheck(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    with SentinelStore(cfg.database_path) as store:
        last_ok = store.get_meta("last_immunefi_ok_at")
        if not last_ok:
            print("UNHEALTHY: no successful Immunefi poll recorded", file=sys.stderr)
            return 1
        dt = datetime.fromisoformat(last_ok)
        age_sec = (datetime.now(timezone.utc) - dt).total_seconds()
        max_age = max(600, 4 * cfg.polling.immunefi_interval_sec)
        if age_sec > max_age:
            print(f"UNHEALTHY: last_immunefi_ok_at is {age_sec:.0f}s old (> {max_age}s)", file=sys.stderr)
            return 1
        print(f"OK (last poll {age_sec:.0f}s ago)")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sentinel",
        description="Sentinel — Real-Time 3-Plane Bounty, Scope & Codebase Monitor",
    )
    parser.add_argument("--config", help="Path to config.yaml", default=None)
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logs")

    sub = parser.add_subparsers(dest="command", required=True)

    p_seed = sub.add_parser("seed", help="Silently seed initial baseline without alerts")
    p_seed.add_argument("--fast", action="store_true", help="Skip RSC detail fetch for programs already in bounties.json with assets")
    p_seed.add_argument("--limit", type=int, default=None, help="Limit number of programs to seed")

    p_check = sub.add_parser("check-once", help="Run a single poll across all enabled planes")
    p_check.add_argument("--dry-run", action="store_true", help="Do not modify DB or send webhooks")
    p_check.add_argument("--print", dest="print_alerts", action="store_true", help="Print detected events")

    sub.add_parser("run", help="Run 24/7 monitoring daemon")

    p_test = sub.add_parser("test-alert", help="Send a test alert to configured webhooks")
    p_test.add_argument("--priority", choices=["P0", "P1", "P2"], default="P0")

    p_diff = sub.add_parser("diff", help="Show diff for a program slug")
    p_diff.add_argument("slug", help="Immunefi program slug (e.g. sbtc)")
    p_diff.add_argument("--live", action="store_true", help="Compare stored baseline against live RSC")

    sub.add_parser("stats", help="Print SQLite database & watcher stats")
    sub.add_parser("healthcheck", help="Exit 0 if daemon polled recently, else 1")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if args.command == "seed":
        return asyncio.run(_cmd_seed(args))
    if args.command == "check-once":
        return asyncio.run(_cmd_check_once(args))
    if args.command == "run":
        return asyncio.run(_cmd_run(args))
    if args.command == "test-alert":
        return asyncio.run(_cmd_test_alert(args))
    if args.command == "diff":
        return asyncio.run(_cmd_diff(args))
    if args.command == "stats":
        return _cmd_stats(args)
    if args.command == "healthcheck":
        return _cmd_healthcheck(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
