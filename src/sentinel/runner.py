from __future__ import annotations

import asyncio
import logging
import random
import signal
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sentinel.config import SentinelConfig
from sentinel.engine.differ import diff_programs
from sentinel.engine.enricher import enrich_events, matches_filters
from sentinel.http_client import SentinelHttpClient, UpstreamBlockedError
from sentinel.ingest.evm_watcher import poll_evm_chain_targets
from sentinel.ingest.github_watcher import (
    poll_github_org_repos,
    poll_github_repos_graphql,
    poll_github_subpath_target,
)
from sentinel.ingest.immunefi_api import fetch_public_api_catalog, fetch_sitemap_slugs
from sentinel.ingest.immunefi_rsc import (
    RscParseError,
    fetch_live_index,
    fetch_program_detail_rsc,
)
from sentinel.ingest.targets import extract_program_targets
from sentinel.models import (
    ChangeEvent,
    EventType,
    EvmTarget,
    GitTarget,
    IndexEntry,
    Priority,
    ProgramSnapshot,
    make_dedupe_key,
    utc_now_iso,
)
from sentinel.notify.outbox_worker import drain_outbox, ping_healthcheck
from sentinel.store.sqlite_wal import SentinelStore
from sentinel.web import start_http_server

logger = logging.getLogger("sentinel")


@dataclass
class TickReport:
    source: str = "rsc"
    checked_index: int = 0
    fetched_details: int = 0
    events: list[ChangeEvent] = field(default_factory=list)
    enqueued: int = 0
    deactivated: int = 0


def _index_matches_filters(entry: IndexEntry, cfg: SentinelConfig) -> bool:
    slug = entry.slug.lower()
    if slug in {s.lower() for s in cfg.filters.ignore_slugs}:
        return False
    if slug in {s.lower() for s in cfg.filters.watchlist_slugs}:
        return True
    if entry.kind == "audit-competition" and not cfg.filters.include_competitions:
        return False
    if entry.max_bounty < cfg.filters.min_max_bounty:
        return False
    if cfg.filters.program_types and entry.program_types:
        allowed = {p.lower() for p in cfg.filters.program_types}
        if not ({p.lower() for p in entry.program_types} & allowed):
            return False
    if cfg.filters.languages and entry.languages:
        allowed_l = {lang.lower() for lang in cfg.filters.languages}
        if not ({lang.lower() for lang in entry.languages} & allowed_l):
            return False
    return True


def _needs_detail_fetch(entry: IndexEntry, existing: dict[str, Any] | None) -> bool:
    if existing is None:
        return True
    if entry.updated_date and entry.updated_date != existing.get("updated_date"):
        return True
    if bool(entry.paused_at is not None) != bool(existing.get("is_paused")):
        return True
    if abs((entry.max_bounty or 0.0) - float(existing.get("max_bounty") or 0.0)) > 1e-6:
        return True
    return False


async def _fetch_details_concurrent(
    client: SentinelHttpClient,
    entries: list[IndexEntry],
) -> list[ProgramSnapshot]:
    async def _one(entry: IndexEntry) -> ProgramSnapshot | None:
        try:
            return await fetch_program_detail_rsc(
                client, entry.slug, kind=entry.kind, index_entry=entry
            )
        except Exception as exc:
            logger.warning("Failed RSC detail fetch for %s: %s", entry.slug, exc)
            return None

    results = await asyncio.gather(*(_one(e) for e in entries))
    return [r for r in results if r is not None]


def _health_event(title: str, summary: str, fingerprint: str) -> ChangeEvent:
    return ChangeEvent(
        dedupe_key=make_dedupe_key("_system", EventType.SYSTEM_HEALTH, fingerprint),
        priority=Priority.P2,
        event_type=EventType.SYSTEM_HEALTH,
        slug="_system",
        project="Immunefi Sentinel",
        program_url="https://immunefi.com/bug-bounty/",
        title=f"[HEALTH] {title}",
        summary=summary,
    )


async def seed_baseline(
    store: SentinelStore,
    cfg: SentinelConfig,
    *,
    client: SentinelHttpClient | None = None,
    fast: bool = False,
    limit: int | None = None,
) -> dict[str, int]:
    """Silently snapshot all active programs, Git SHAs, and EVM proxy slots."""
    owns_client = client is None
    if client is None:
        client = SentinelHttpClient()

    try:
        index_entries, (api_etag, api_catalog) = await asyncio.gather(
            fetch_live_index(client),
            fetch_public_api_catalog(client, None),
        )
        if api_etag:
            store.set_meta("public_api_etag", api_etag)

        api_by_slug = {p.slug: p for p in (api_catalog or [])}
        index_by_slug = {e.slug: e for e in index_entries}

        filtered_entries = [e for e in index_entries if _index_matches_filters(e, cfg)]
        if limit is not None and limit > 0:
            filtered_entries = filtered_entries[:limit]

        if fast:
            # In --fast mode, only fetch RSC /scope/ for audit competitions or hidden-asset programs
            to_fetch_rsc = [
                e
                for e in filtered_entries
                if e.kind == "audit-competition"
                or e.slug not in api_by_slug
                or not api_by_slug[e.slug].assets
            ]
        else:
            to_fetch_rsc = filtered_entries

        logger.info(
            "Seeding %d programs (%d RSC /scope/ fetches)...",
            len(filtered_entries),
            len(to_fetch_rsc),
        )
        rsc_snaps = await _fetch_details_concurrent(client, to_fetch_rsc)
        rsc_by_slug = {s.slug: s for s in rsc_snaps}

        seeded_count = 0
        for entry in filtered_entries:
            snap = rsc_by_slug.get(entry.slug) or api_by_slug.get(entry.slug)
            if snap is None:
                continue
            if not matches_filters(snap, cfg.filters):
                continue
            git_targets, evm_targets = extract_program_targets(snap)
            store.commit_program_update(
                snap, [], git_targets, evm_targets, enqueue_alerts=False
            )
            seeded_count += 1

        # Seed GitHub & EVM watcher baselines silently
        if cfg.planes.github_watcher and cfg.github_token:
            await run_github_tick(store, cfg, client=client, seed_only=True, batch_all=True)
        elif cfg.planes.github_watcher:
            logger.info("Skipping bulk GitHub seed (no GITHUB_TOKEN set; will shard lazily).")
        if cfg.planes.evm_proxy_watcher:
            await run_evm_tick(store, cfg, client=client, seed_only=True)

        now = utc_now_iso()
        store.set_meta("seeded_at", now)
        store.set_meta("last_immunefi_ok_at", now)
        store.set_meta("rsc_consecutive_failures", "0")
        logger.info("Seed complete: %d programs baselined.", seeded_count)
        return {
            "seeded_programs": seeded_count,
            "rsc_fetched": len(rsc_by_slug),
            "index_total": len(index_by_slug),
        }
    finally:
        if owns_client:
            await client.aclose()


async def run_immunefi_tick(
    store: SentinelStore,
    cfg: SentinelConfig,
    *,
    client: SentinelHttpClient | None = None,
    dry_run: bool = False,
) -> TickReport:
    """Run one Plane-1 Immunefi poll cycle with automatic public-api failover."""
    owns_client = client is None
    if client is None:
        client = SentinelHttpClient()

    report = TickReport()
    existing_meta = store.get_all_active_programs_meta()

    try:
        try:
            index_entries = await fetch_live_index(client)
            report.checked_index = len(index_entries)
            store.set_meta("rsc_consecutive_failures", "0")
        except (RscParseError, UpstreamBlockedError, Exception) as exc:
            fails = int(store.get_meta("rsc_consecutive_failures", "0") or 0) + 1
            store.set_meta("rsc_consecutive_failures", str(fails))
            logger.warning("RSC index fetch failed (%d): %s", fails, exc)

            if fails == 3 and not dry_run:
                hour_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
                health_ev = _health_event(
                    "RSC Parser Degraded — Failing Over to bounties.json",
                    f"3 consecutive RSC index failures ({exc}). Using public-api/bounties.json.",
                    f"rsc_failover:{hour_bucket}",
                )
                store.enqueue_events([health_ev])

            # Failover to public-api/bounties.json
            return await _run_public_api_reconcile(
                store, cfg, client, dry_run=dry_run, is_failover=True
            )

        filtered_entries = [e for e in index_entries if _index_matches_filters(e, cfg)]
        to_fetch = [e for e in filtered_entries if _needs_detail_fetch(e, existing_meta.get(e.slug))]

        if to_fetch:
            snapshots = await _fetch_details_concurrent(client, to_fetch)
            report.fetched_details = len(snapshots)
            for snap in snapshots:
                if not matches_filters(snap, cfg.filters):
                    continue
                old_snap = store.get_program(snap.slug)
                raw_events = diff_programs(old_snap, snap)
                enriched = enrich_events(snap, raw_events, cfg.filters)
                if not cfg.notifications.include_p3_alerts:
                    enriched = [e for e in enriched if e.priority != Priority.P3]

                report.events.extend(enriched)
                if not dry_run:
                    git_targets, evm_targets = extract_program_targets(snap)
                    report.enqueued += store.commit_program_update(
                        snap, enriched, git_targets, evm_targets, enqueue_alerts=True
                    )

        # Confirm absence across N ticks before marking removed
        live_slugs = {e.slug for e in index_entries}
        missing_slugs = [slug for slug in existing_meta if slug not in live_slugs]
        if missing_slugs and not dry_run:
            deactivated = store.increment_missing_and_deactivate(
                missing_slugs, cfg.polling.missing_confirmations_before_remove
            )
            for old_snap in deactivated:
                ev = ChangeEvent(
                    dedupe_key=make_dedupe_key(
                        old_snap.slug,
                        EventType.PROGRAM_REMOVED,
                        utc_now_iso()[:13],
                    ),
                    priority=Priority.P2,
                    event_type=EventType.PROGRAM_REMOVED,
                    slug=old_snap.slug,
                    project=old_snap.project,
                    program_url=old_snap.url,
                    title=f"[P2] {old_snap.project} — Program Removed or Delisted",
                    summary=f"**{old_snap.project}** (`{old_snap.slug}`) is no longer listed in active Immunefi indexes.",
                )
                enriched = enrich_events(old_snap, [ev], cfg.filters)
                report.events.extend(enriched)
                report.enqueued += store.enqueue_events(enriched)
                report.deactivated += 1

        if not dry_run:
            store.set_meta("last_immunefi_ok_at", utc_now_iso())
            await ping_healthcheck(client, cfg.notifications.healthcheck_ping_url)

        return report
    finally:
        if owns_client:
            await client.aclose()


async def _run_public_api_reconcile(
    store: SentinelStore,
    cfg: SentinelConfig,
    client: SentinelHttpClient,
    *,
    dry_run: bool = False,
    is_failover: bool = False,
) -> TickReport:
    """Reconcile against public-api/bounties.json (+ sitemap check) without losing RSC codebases."""
    report = TickReport(source="public_api" if is_failover else "reconcile")
    etag = store.get_meta("public_api_etag")
    new_etag, catalog = await fetch_public_api_catalog(client, etag)
    if new_etag and not dry_run:
        store.set_meta("public_api_etag", new_etag)

    if catalog is not None:
        report.checked_index = len(catalog)
        for snap in catalog:
            if not matches_filters(snap, cfg.filters):
                continue
            old_snap = store.get_program(snap.slug)
            if old_snap is not None:
                # Preserve RSC-only codebases when reconciling from public_api
                snap.codebases = old_snap.codebases
            raw_events = diff_programs(old_snap, snap)
            enriched = enrich_events(snap, raw_events, cfg.filters)
            if not cfg.notifications.include_p3_alerts:
                enriched = [e for e in enriched if e.priority != Priority.P3]
            if enriched or old_snap is None:
                report.events.extend(enriched)
                if not dry_run:
                    git_targets, evm_targets = extract_program_targets(snap)
                    report.enqueued += store.commit_program_update(
                        snap, enriched, git_targets, evm_targets, enqueue_alerts=True
                    )

    # Also check sitemap-dynamic.xml for any slug not in store yet
    try:
        sitemap_slugs = await fetch_sitemap_slugs(client)
        existing_meta = store.get_all_active_programs_meta()
        missing_in_store = [
            (slug, kind)
            for slug, (kind, _lm) in sitemap_slugs.items()
            if slug not in existing_meta
        ]
        if missing_in_store and not is_failover:
            logger.info("Sitemap reconciler found %d untracked slugs", len(missing_in_store))
    except Exception as exc:
        logger.debug("Sitemap reconcile skipped: %s", exc)

    if not dry_run:
        store.set_meta("last_reconcile_at", utc_now_iso())
        store.set_meta("last_immunefi_ok_at", utc_now_iso())
    return report


async def run_github_tick(
    store: SentinelStore,
    cfg: SentinelConfig,
    *,
    client: SentinelHttpClient | None = None,
    seed_only: bool = False,
    dry_run: bool = False,
    batch_all: bool = False,
) -> list[ChangeEvent]:
    """Poll Plane-2 GitHub targets (GraphQL batch for repos, ETag REST for subpaths/orgs)."""
    owns_client = client is None
    if client is None:
        client = SentinelHttpClient()

    try:
        raw_targets, slug_map = store.get_targets_by_plane("git")
        if not raw_targets:
            return []

        targets = [GitTarget.model_validate(t) for t in raw_targets]
        watcher_states = store.get_watcher_states("git")

        # Sort by oldest last_checked_at so shards rotate evenly
        targets.sort(key=lambda t: (watcher_states.get(t.target_key, (None, {}, ""))[2]))
        if not batch_all:
            targets = targets[: cfg.polling.github_batch_size]

        events: list[ChangeEvent] = []
        repo_targets = [t for t in targets if t.kind == "repo"]
        subpath_targets = [t for t in targets if t.kind == "subpath"]
        org_targets = [t for t in targets if t.kind == "org"]

        # 1. GraphQL batch for repo targets (requires token)
        if cfg.github_token and repo_targets:
            stored_repo_states = {
                t.target_key: watcher_states[t.target_key][1]
                for t in repo_targets
                if t.target_key in watcher_states
            }
            new_states, gql_events = await poll_github_repos_graphql(
                client,
                cfg.github_token,
                repo_targets,
                stored_repo_states,
                slug_map,
                seed_only=seed_only,
            )
            if not dry_run:
                for tkey, st in new_states.items():
                    store.upsert_watcher_state(tkey, "git", None, st)
            events.extend(gql_events)

        # 2. Subpath & Org REST ETag polling (only run unauthenticated if token is set or small count)
        rest_targets = subpath_targets + org_targets
        if not cfg.github_token and not seed_only:
            rest_targets = rest_targets[:5]

        for t in rest_targets:
            prev_etag, prev_state, _ = watcher_states.get(t.target_key, (None, None, ""))
            programs = slug_map.get(t.target_key, [])
            try:
                if t.kind == "subpath":
                    new_etag, new_state, evs = await poll_github_subpath_target(
                        client,
                        cfg.github_token,
                        t,
                        prev_etag,
                        prev_state,
                        programs,
                        seed_only=seed_only,
                    )
                else:
                    new_etag, new_state, evs = await poll_github_org_repos(
                        client,
                        cfg.github_token,
                        t,
                        prev_etag,
                        prev_state,
                        programs,
                        seed_only=seed_only,
                    )
            except RuntimeError as exc:
                logger.warning("GitHub watcher stopping shard early: %s", exc)
                break
            if not dry_run and new_state is not None:
                store.upsert_watcher_state(t.target_key, "git", new_etag, new_state)
            events.extend(evs)

        if events and not dry_run and not seed_only:
            store.enqueue_events(events)
        return events
    finally:
        if owns_client:
            await client.aclose()


async def run_evm_tick(
    store: SentinelStore,
    cfg: SentinelConfig,
    *,
    client: SentinelHttpClient | None = None,
    seed_only: bool = False,
    dry_run: bool = False,
) -> list[ChangeEvent]:
    """Poll Plane-3 EVM proxy implementation slots across configured chains."""
    owns_client = client is None
    if client is None:
        client = SentinelHttpClient()

    try:
        raw_targets, slug_map = store.get_targets_by_plane("evm")
        if not raw_targets:
            return []

        targets = [EvmTarget.model_validate(t) for t in raw_targets]
        watcher_states = store.get_watcher_states("evm")
        stored_states = {k: v[1] for k, v in watcher_states.items()}

        by_chain: dict[str, list[EvmTarget]] = {}
        for t in targets:
            by_chain.setdefault(t.chain, []).append(t)

        events: list[ChangeEvent] = []

        async def _poll_chain(chain: str, chain_targets: list[EvmTarget]) -> None:
            rpc_url = cfg.evm_rpcs.get(chain)
            if not rpc_url:
                return
            try:
                new_states, evs = await poll_evm_chain_targets(
                    client,
                    chain,
                    rpc_url,
                    chain_targets,
                    stored_states,
                    slug_map,
                    seed_only=seed_only,
                )
                if not dry_run:
                    for tkey, st in new_states.items():
                        store.upsert_watcher_state(tkey, "evm", None, st)
                events.extend(evs)
            except Exception as exc:
                logger.warning("EVM RPC poll failed for %s: %s", chain, exc)

        await asyncio.gather(*(_poll_chain(c, ts) for c, ts in by_chain.items()))

        if events and not dry_run and not seed_only:
            store.enqueue_events(events)
        return events
    finally:
        if owns_client:
            await client.aclose()


async def run_daemon(store: SentinelStore, cfg: SentinelConfig) -> None:
    """Run all enabled monitoring planes + outbox worker continuously until SIGINT/SIGTERM."""
    if not store.get_meta("seeded_at"):
        logger.info("No baseline found in SQLite; running initial silent seed...")
        await seed_baseline(store, cfg)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    client = SentinelHttpClient()
    http_server = None

    async def _on_http_tick() -> dict[str, object]:
        rep = await run_immunefi_tick(store, cfg, client=client)
        delivered, failed = await drain_outbox(store, client, cfg.notifications)
        return {
            "checked": rep.checked_index,
            "fetched": rep.fetched_details,
            "enqueued": rep.enqueued,
            "delivered": delivered,
            "failed": failed,
        }

    if cfg.http_bind_port:
        http_server = await start_http_server(
            cfg.http_bind_port, store, cfg.tick_secret, _on_http_tick
        )
        logger.info("HTTP /healthz + /tick listening on port %d", cfg.http_bind_port)

    async def _immunefi_loop() -> None:
        while not stop_event.is_set():
            try:
                if cfg.planes.immunefi_rsc:
                    rep = await run_immunefi_tick(store, cfg, client=client)
                    logger.info(
                        "Immunefi tick (%s): index=%d fetched=%d enqueued=%d",
                        rep.source,
                        rep.checked_index,
                        rep.fetched_details,
                        rep.enqueued,
                    )
            except Exception as exc:
                logger.exception("Unhandled error in Immunefi loop: %s", exc)

            delay = cfg.polling.immunefi_interval_sec + random.uniform(
                -cfg.polling.jitter_sec, cfg.polling.jitter_sec
            )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=max(15.0, delay))
            except asyncio.TimeoutError:
                pass

    async def _reconcile_loop() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=float(cfg.polling.reconcile_interval_sec)
                )
            except asyncio.TimeoutError:
                try:
                    await _run_public_api_reconcile(store, cfg, client)
                except Exception as exc:
                    logger.warning("Reconcile loop error: %s", exc)

    async def _github_loop() -> None:
        while not stop_event.is_set():
            try:
                if cfg.planes.github_watcher:
                    evs = await run_github_tick(store, cfg, client=client)
                    if evs:
                        logger.info("GitHub watcher detected %d events", len(evs))
            except Exception as exc:
                logger.warning("GitHub loop error: %s", exc)
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=float(cfg.polling.github_interval_sec)
                )
            except asyncio.TimeoutError:
                pass

    async def _evm_loop() -> None:
        while not stop_event.is_set():
            try:
                if cfg.planes.evm_proxy_watcher:
                    evs = await run_evm_tick(store, cfg, client=client)
                    if evs:
                        logger.info("EVM proxy watcher detected %d upgrades", len(evs))
            except Exception as exc:
                logger.warning("EVM loop error: %s", exc)
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=float(cfg.polling.evm_interval_sec)
                )
            except asyncio.TimeoutError:
                pass

    async def _outbox_loop() -> None:
        while not stop_event.is_set():
            try:
                delivered, failed = await drain_outbox(store, client, cfg.notifications)
                if delivered or failed:
                    logger.info("Outbox drained: delivered=%d failed=%d", delivered, failed)
            except Exception as exc:
                logger.warning("Outbox loop error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

    tasks = [
        asyncio.create_task(_immunefi_loop()),
        asyncio.create_task(_reconcile_loop()),
        asyncio.create_task(_github_loop()),
        asyncio.create_task(_evm_loop()),
        asyncio.create_task(_outbox_loop()),
    ]
    try:
        await stop_event.wait()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if http_server is not None:
            http_server.close()
            await http_server.wait_closed()
        await client.aclose()
