from __future__ import annotations

from sentinel.engine.markdown_extract import (
    build_compact_unified_diff,
    extract_code_references,
    find_repo_ref_replacements,
    normalize_prose,
)
from sentinel.models import (
    AssetItem,
    ChangeEvent,
    EventType,
    Priority,
    ProgramSnapshot,
    make_dedupe_key,
)

_HIGH_SIGNAL_ASSET_TYPES = {"smart_contract", "blockchain_dlt"}


def _is_code_asset(asset: AssetItem) -> bool:
    if asset.type in _HIGH_SIGNAL_ASSET_TYPES:
        return True
    low = asset.url.lower()
    return "github.com/" in low or "gitlab.com/" in low or "bitbucket.org/" in low


def _fmt_usd(amount: float | None) -> str:
    if amount is None:
        return "N/A"
    if amount >= 1_000_000:
        return f"${amount / 1_000_000:.2f}M".rstrip("0").rstrip(".") + (
            "M" if "." not in f"{amount / 1_000_000:.2f}".rstrip("0").rstrip(".") else ""
        )
    return f"${amount:,.0f}"


def _format_usd_clean(amount: float | None) -> str:
    if amount is None:
        return "N/A"
    return f"${amount:,.0f}"


def diff_programs(
    old: ProgramSnapshot | None, new: ProgramSnapshot
) -> list[ChangeEvent]:
    """Compute prioritized semantic ChangeEvents between old and new ProgramSnapshots."""
    events: list[ChangeEvent] = []
    if new.platform == "immunefi":
        scope_url = f"https://immunefi.com/{new.kind}/{new.slug}/scope/"
    else:
        scope_url = new.url

    # 1. Brand-new program
    if old is None:
        kind_label = "Audit Competition" if new.kind == "audit-competition" else "Bug Bounty"
        langs = ", ".join(new.languages) if new.languages else "Unspecified"
        ecos = ", ".join(new.ecosystems[:4]) if new.ecosystems else "Unspecified"
        summary = (
            f"New {kind_label}: **{new.project}** (`{new.slug}`) | "
            f"Max Bounty: **{_format_usd_clean(new.max_bounty)}** | "
            f"Languages: `{langs}` | Ecosystems: `{ecos}` | "
            f"Assets: `{len(new.assets)}`, Codebases: `{len(new.codebases)}`"
        )
        links: list[tuple[str, str]] = [("Scope", scope_url)]
        if new.github_url:
            links.append(("GitHub", new.github_url))
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.NEW_PROGRAM, new.launch_date or new.updated_date or "new"
                ),
                priority=Priority.P0,
                event_type=EventType.NEW_PROGRAM,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P0] {new.project} — New {kind_label} Launched",
                summary=summary,
                details={
                    "kind": new.kind,
                    "max_bounty": new.max_bounty,
                    "assets_count": len(new.assets),
                    "codebases_count": len(new.codebases),
                    "languages": new.languages,
                    "ecosystems": new.ecosystems,
                },
                links=links,
            )
        )
        return events

    # 2. Pause / Resume & Audit Competition status
    if old.is_paused and not new.is_paused:
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.PROGRAM_RESUMED, new.updated_date or "resumed"
                ),
                priority=Priority.P0,
                event_type=EventType.PROGRAM_RESUMED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P0] {new.project} — Program Resumed",
                summary=f"**{new.project}** is no longer paused and is accepting submissions again.",
                links=[("Scope", scope_url)],
            )
        )
    elif not old.is_paused and new.is_paused:
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.PROGRAM_PAUSED, new.paused_at or new.updated_date or "paused"
                ),
                priority=Priority.P2,
                event_type=EventType.PROGRAM_PAUSED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P2] {new.project} — Program Paused",
                summary=f"**{new.project}** has been paused (`pausedAt={new.paused_at}`).",
                links=[("Scope", scope_url)],
            )
        )

    if (
        old.audit_competition_status != new.audit_competition_status
        and new.audit_competition_status is not None
    ):
        prio = Priority.P0 if new.audit_competition_status.upper() == "LIVE" else Priority.P2
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug,
                    EventType.COMPETITION_STATUS_CHANGED,
                    f"{old.audit_competition_status}->{new.audit_competition_status}",
                ),
                priority=prio,
                event_type=EventType.COMPETITION_STATUS_CHANGED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=(
                    f"[{prio.value}] {new.project} — Competition Status: "
                    f"{new.audit_competition_status}"
                ),
                summary=(
                    f"Competition status changed from `{old.audit_competition_status}` "
                    f"to `{new.audit_competition_status}`."
                ),
                links=[("Scope", scope_url)],
            )
        )

    # 3. programCodebases[] diff (skip if new snapshot came from public_api fallback)
    if new.source == "rsc":
        old_cb_by_id = {c.id: c for c in old.codebases}
        new_cb_by_id = {c.id: c for c in new.codebases}
        old_cb_urls = {c.url.lower() for c in old.codebases}
        new_cb_urls = {c.url.lower() for c in new.codebases}

        added_cbs = [
            c
            for cid, c in new_cb_by_id.items()
            if cid not in old_cb_by_id and c.url.lower() not in old_cb_urls
        ]
        removed_cbs = [
            c
            for cid, c in old_cb_by_id.items()
            if cid not in new_cb_by_id and c.url.lower() not in new_cb_urls
        ]
        updated_cbs = [
            (old_cb_by_id[cid], c)
            for cid, c in new_cb_by_id.items()
            if cid in old_cb_by_id and old_cb_by_id[cid].url != c.url
        ]

        if added_cbs:
            urls = [c.url for c in added_cbs]
            events.append(
                ChangeEvent(
                    dedupe_key=make_dedupe_key(new.slug, EventType.CODEBASE_ADDED, sorted(urls)),
                    priority=Priority.P0,
                    event_type=EventType.CODEBASE_ADDED,
                    slug=new.slug,
                    project=new.project,
                    program_url=scope_url,
                    title=f"[P0] {new.project} — New Codebase Added ({len(added_cbs)})",
                    summary="\n".join(f"+ `{c.url}` ({c.title or 'Codebase'})" for c in added_cbs[:8]),
                    details={"added_urls": urls},
                    links=[("Scope", scope_url)]
                    + [(c.title or "Codebase", c.url) for c in added_cbs[:3]],
                )
            )
        if updated_cbs:
            events.append(
                ChangeEvent(
                    dedupe_key=make_dedupe_key(
                        new.slug,
                        EventType.CODEBASE_UPDATED,
                        [(o.url, n.url) for o, n in updated_cbs],
                    ),
                    priority=Priority.P1,
                    event_type=EventType.CODEBASE_UPDATED,
                    slug=new.slug,
                    project=new.project,
                    program_url=scope_url,
                    title=f"[P1] {new.project} — Codebase URL Updated",
                    summary="\n".join(f"- `{o.url}`\n+ `{n.url}`" for o, n in updated_cbs[:6]),
                    links=[("Scope", scope_url)],
                )
            )
        if removed_cbs:
            urls = [c.url for c in removed_cbs]
            events.append(
                ChangeEvent(
                    dedupe_key=make_dedupe_key(new.slug, EventType.CODEBASE_REMOVED, sorted(urls)),
                    priority=Priority.P2,
                    event_type=EventType.CODEBASE_REMOVED,
                    slug=new.slug,
                    project=new.project,
                    program_url=scope_url,
                    title=f"[P2] {new.project} — Codebase Removed ({len(removed_cbs)})",
                    summary="\n".join(f"- `{c.url}`" for c in removed_cbs[:8]),
                    links=[("Scope", scope_url)],
                )
            )

    # 4. assets[] diff (ID-keyed, immune to shuffling & ID regeneration for identical URLs)
    old_a_by_id = {a.id: a for a in old.assets}
    new_a_by_id = {a.id: a for a in new.assets}
    old_a_urls = {a.url.lower() for a in old.assets}
    new_a_urls = {a.url.lower() for a in new.assets}

    added_assets = [
        a
        for aid, a in new_a_by_id.items()
        if aid not in old_a_by_id and a.url.lower() not in old_a_urls
    ]
    removed_assets = [
        a
        for aid, a in old_a_by_id.items()
        if aid not in new_a_by_id and a.url.lower() not in new_a_urls
    ]
    url_changed_assets: list[tuple[AssetItem, AssetItem]] = []
    meta_changed_assets: list[tuple[AssetItem, AssetItem]] = []

    for aid, new_a in new_a_by_id.items():
        if aid not in old_a_by_id:
            continue
        old_a = old_a_by_id[aid]
        if old_a.url != new_a.url:
            url_changed_assets.append((old_a, new_a))
        elif (
            old_a.revision != new_a.revision
            or old_a.is_primacy_of_impact != new_a.is_primacy_of_impact
            or old_a.is_safe_harbor != new_a.is_safe_harbor
            or old_a.description != new_a.description
        ):
            meta_changed_assets.append((old_a, new_a))

    if added_assets:
        has_code = any(_is_code_asset(a) for a in added_assets)
        prio = Priority.P0 if has_code else Priority.P1
        lines = [
            f"+ [{a.type}] `{a.url}`" + (f" — {a.description}" if a.description else "")
            for a in added_assets[:10]
        ]
        if len(added_assets) > 10:
            lines.append(f"... and {len(added_assets) - 10} more")
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.ASSET_ADDED, sorted(a.url for a in added_assets)
                ),
                priority=prio,
                event_type=EventType.ASSET_ADDED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[{prio.value}] {new.project} — {len(added_assets)} New Asset(s) in Scope",
                summary="\n".join(lines),
                details={"added_urls": [a.url for a in added_assets]},
                links=[("Scope", scope_url)]
                + [("New Asset", a.url) for a in added_assets[:2] if a.url.startswith("http")],
            )
        )

    if url_changed_assets:
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug,
                    EventType.ASSET_URL_CHANGED,
                    [(o.url, n.url) for o, n in url_changed_assets],
                ),
                priority=Priority.P0,
                event_type=EventType.ASSET_URL_CHANGED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P0] {new.project} — In-Scope Asset URL Replaced",
                summary="\n".join(
                    f"- `{o.url}`\n+ `{n.url}`" for o, n in url_changed_assets[:6]
                ),
                links=[("Scope", scope_url)],
            )
        )

    if meta_changed_assets:
        high_signal = any(
            o.revision != n.revision or o.is_primacy_of_impact != n.is_primacy_of_impact
            for o, n in meta_changed_assets
        )
        prio = Priority.P1 if high_signal else Priority.P2
        lines = []
        for o, n in meta_changed_assets[:6]:
            diffs = []
            if o.revision != n.revision:
                diffs.append(f"rev {o.revision}→{n.revision}")
            if o.is_primacy_of_impact != n.is_primacy_of_impact:
                diffs.append(f"primacy={n.is_primacy_of_impact}")
            if o.is_safe_harbor != n.is_safe_harbor:
                diffs.append(f"safeHarbor={n.is_safe_harbor}")
            if o.description != n.description:
                diffs.append("description updated")
            lines.append(f"~ `{n.url}` ({', '.join(diffs)})")
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug,
                    EventType.ASSET_UPDATED,
                    [(n.id, n.revision, n.is_primacy_of_impact) for _, n in meta_changed_assets],
                ),
                priority=prio,
                event_type=EventType.ASSET_UPDATED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[{prio.value}] {new.project} — Asset Scope Metadata Updated",
                summary="\n".join(lines),
                links=[("Scope", scope_url)],
            )
        )

    if removed_assets:
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.ASSET_REMOVED, sorted(a.url for a in removed_assets)
                ),
                priority=Priority.P2,
                event_type=EventType.ASSET_REMOVED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P2] {new.project} — {len(removed_assets)} Asset(s) Removed from Scope",
                summary="\n".join(f"- [{a.type}] `{a.url}`" for a in removed_assets[:8]),
                links=[("Scope", scope_url)],
            )
        )

    # 5. Prose / assetsBodyV2 / knownIssues / outOfScope / audits
    if normalize_prose(old.assets_body_v2) != normalize_prose(new.assets_body_v2):
        old_refs = extract_code_references(old.assets_body_v2)
        new_refs = extract_code_references(new.assets_body_v2)
        new_urls = new_refs.github_urls - old_refs.github_urls
        new_addrs = new_refs.evm_addresses - old_refs.evm_addresses
        new_shas = new_refs.commit_shas - old_refs.commit_shas
        new_tags = new_refs.version_tags - old_refs.version_tags
        compare_links = find_repo_ref_replacements(old.assets_body_v2, new.assets_body_v2)
        diff_snippet = build_compact_unified_diff(old.assets_body_v2, new.assets_body_v2)

        if new_urls or new_addrs or new_shas or new_tags:
            old_repos = {
                "/".join(u.split("/", 5)[:5]).lower() for u in old_refs.github_urls
            }
            new_repos = {
                "/".join(u.split("/", 5)[:5]).lower() for u in new_refs.github_urls
            }
            brand_new_repos = new_repos - old_repos
            prio = Priority.P0 if (brand_new_repos or new_addrs) else Priority.P1
            highlights = []
            if new_urls:
                highlights.append(f"New GitHub refs: {', '.join(sorted(new_urls)[:3])}")
            if new_addrs:
                highlights.append(f"New addresses: {', '.join(sorted(new_addrs)[:3])}")
            if new_shas:
                highlights.append(f"New commit SHAs: {', '.join(sorted(new_shas)[:4])}")
            if new_tags:
                highlights.append(f"New tags: {', '.join(sorted(new_tags)[:4])}")
            events.append(
                ChangeEvent(
                    dedupe_key=make_dedupe_key(
                        new.slug,
                        EventType.SCOPE_PROSE_CODE_REF_CHANGED,
                        sorted(new_urls | new_addrs | new_shas | new_tags),
                    ),
                    priority=prio,
                    event_type=EventType.SCOPE_PROSE_CODE_REF_CHANGED,
                    slug=new.slug,
                    project=new.project,
                    program_url=scope_url,
                    title=(
                        f"[{prio.value}] {new.project} — Scope Notes Updated "
                        f"with New Code/Commit Refs"
                    ),
                    summary=" | ".join(highlights),
                    diff_text=diff_snippet,
                    links=[("Scope", scope_url)] + [("Compare", u) for u in compare_links[:2]],
                )
            )
        else:
            events.append(
                ChangeEvent(
                    dedupe_key=make_dedupe_key(
                        new.slug, EventType.SCOPE_RULES_UPDATED, ("assetsBodyV2", diff_snippet)
                    ),
                    priority=Priority.P2,
                    event_type=EventType.SCOPE_RULES_UPDATED,
                    slug=new.slug,
                    project=new.project,
                    program_url=scope_url,
                    title=f"[P2] {new.project} — Scope Description (`assetsBodyV2`) Updated",
                    summary="Scope instructions updated (no new repo/SHA/address tokens detected).",
                    diff_text=diff_snippet,
                    links=[("Scope", scope_url)],
                )
            )

    if normalize_prose(old.known_issues) != normalize_prose(new.known_issues):
        diff_snippet = build_compact_unified_diff(old.known_issues, new.known_issues)
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.KNOWN_ISSUES_UPDATED, diff_snippet
                ),
                priority=Priority.P2,
                event_type=EventType.KNOWN_ISSUES_UPDATED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P2] {new.project} — Known Issues Updated",
                summary="Known issues list changed — check exclusions before submitting.",
                diff_text=diff_snippet,
                links=[("Scope", scope_url)],
            )
        )

    old_oos = normalize_prose(old.out_of_scope_and_rules + "\n" + old.custom_out_of_scope)
    new_oos = normalize_prose(new.out_of_scope_and_rules + "\n" + new.custom_out_of_scope)
    if old_oos != new_oos:
        diff_snippet = build_compact_unified_diff(old_oos, new_oos)
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.SCOPE_RULES_UPDATED, ("oos", diff_snippet)
                ),
                priority=Priority.P2,
                event_type=EventType.SCOPE_RULES_UPDATED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P2] {new.project} — Out-of-Scope & Rules Updated",
                summary="Program rules or out-of-scope exclusions were modified.",
                diff_text=diff_snippet,
                links=[("Scope", scope_url)],
            )
        )

    old_audit_keys = {a.key for a in old.audits}
    added_audits = [a for a in new.audits if a.key not in old_audit_keys]
    if added_audits:
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug, EventType.AUDIT_ADDED, sorted(a.key for a in added_audits)
                ),
                priority=Priority.P2,
                event_type=EventType.AUDIT_ADDED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[P2] {new.project} — New Audit Report Linked ({len(added_audits)})",
                summary="\n".join(
                    f"+ {a.title or 'Audit'}: `{a.url or a.key}`" for a in added_audits[:5]
                ),
                links=[("Scope", scope_url)]
                + [(a.title or "Audit", a.url) for a in added_audits[:2] if a.url.startswith("http")],
            )
        )

    # 6. Rewards & Impacts
    if old.max_bounty != new.max_bounty or old.rewards != new.rewards:
        delta = new.max_bounty - old.max_bounty
        major_bump = (
            delta >= 50_000
            or (old.max_bounty > 0 and delta >= 10_000 and (delta / old.max_bounty) >= 0.25)
        )
        prio = Priority.P0 if major_bump else Priority.P2
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug,
                    EventType.REWARD_CHANGED,
                    {
                        "old_max": old.max_bounty,
                        "new_max": new.max_bounty,
                        "rewards": [r.model_dump(mode="json") for r in new.rewards],
                    },
                ),
                priority=prio,
                event_type=EventType.REWARD_CHANGED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[{prio.value}] {new.project} — Reward Table Updated",
                summary=(
                    f"Max Bounty: **{_format_usd_clean(old.max_bounty)}** → "
                    f"**{_format_usd_clean(new.max_bounty)}**"
                ),
                links=[("Scope", scope_url)],
            )
        )

    old_imp_keys = {i.key for i in old.impacts}
    new_imp_keys = {i.key for i in new.impacts}
    added_imps = [i for i in new.impacts if i.key not in old_imp_keys]
    removed_imps = [i for i in old.impacts if i.key not in new_imp_keys]
    if added_imps or removed_imps:
        has_crit_high = any(i.severity in {"critical", "high"} for i in added_imps)
        prio = Priority.P1 if has_crit_high else Priority.P2
        lines = [f"+ [{i.severity}] {i.title}" for i in added_imps[:5]] + [
            f"- [{i.severity}] {i.title}" for i in removed_imps[:5]
        ]
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    new.slug,
                    EventType.IMPACT_CHANGED,
                    sorted(i.key for i in added_imps) + sorted(i.key for i in removed_imps),
                ),
                priority=prio,
                event_type=EventType.IMPACT_CHANGED,
                slug=new.slug,
                project=new.project,
                program_url=scope_url,
                title=f"[{prio.value}] {new.project} — Accepted Impacts Updated",
                summary="\n".join(lines),
                links=[("Scope", scope_url)],
            )
        )

    return events
