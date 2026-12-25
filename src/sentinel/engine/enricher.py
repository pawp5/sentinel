from __future__ import annotations

from sentinel.config import FilterConfig
from sentinel.models import ChangeEvent, Priority, ProgramSnapshot


def build_roi_badges(snapshot: ProgramSnapshot) -> list[str]:
    """Build concise ROI & triage friction badges for alert embeds."""
    badges: list[str] = []
    if snapshot.max_bounty > 0:
        badges.append(f"💰 Max: ${snapshot.max_bounty:,.0f}")
    if snapshot.vault_balance is not None and snapshot.vault_balance > 0:
        badges.append(f"🏦 Vault: ${snapshot.vault_balance:,.0f}")
    elif snapshot.rewards_pool is not None and snapshot.rewards_pool > 0:
        badges.append(f"🏆 Pool: ${snapshot.rewards_pool:,.0f}")

    if snapshot.primacy == "primacy_of_impact" or any(
        a.is_primacy_of_impact for a in snapshot.assets
    ):
        badges.append("⚡ Primacy of Impact")
    if snapshot.is_safe_harbor_active or any(a.is_safe_harbor for a in snapshot.assets):
        badges.append("🛡️ Safe Harbor")

    badges.append("🪪 KYC Req" if snapshot.kyc else "🪪 No KYC")
    if snapshot.is_pay_to_submit:
        fee = (
            f"${snapshot.pay_to_submit_fee_usdc:g} USDC"
            if snapshot.pay_to_submit_fee_usdc
            else "Yes"
        )
        badges.append(f"💵 Pay-to-Submit: {fee}")

    if snapshot.median_response_minutes is not None and snapshot.median_response_minutes > 0:
        hours = snapshot.median_response_minutes / 60.0
        if hours >= 24:
            badges.append(f"⏱️ Resp: {hours / 24:.1f}d")
        else:
            badges.append(f"⏱️ Resp: {hours:.0f}h")

    if snapshot.languages:
        badges.append("💻 " + " · ".join(snapshot.languages[:3]))

    return badges


def matches_filters(snapshot: ProgramSnapshot, filters: FilterConfig) -> bool:
    """Return True if a program should be monitored/alerted under FilterConfig."""
    slug = snapshot.slug.lower()
    if slug in {s.lower() for s in filters.ignore_slugs}:
        return False
    if slug in {s.lower() for s in filters.watchlist_slugs}:
        return True

    if snapshot.kind == "audit-competition" and not filters.include_competitions:
        return False

    if snapshot.max_bounty < filters.min_max_bounty:
        return False

    if filters.program_types:
        allowed_pt = {p.lower() for p in filters.program_types}
        prog_pt = {p.lower() for p in snapshot.program_types}
        # Audit competitions sometimes omit programType on index; keep if empty
        if prog_pt and not (prog_pt & allowed_pt):
            return False

    if filters.languages:
        allowed_langs = {lang.lower() for lang in filters.languages}
        prog_langs = {lang.lower() for lang in snapshot.languages}
        if not (prog_langs & allowed_langs):
            return False

    return True


def enrich_events(
    snapshot: ProgramSnapshot, events: list[ChangeEvent], filters: FilterConfig
) -> list[ChangeEvent]:
    """Attach ROI badges and apply watchlist priority boost."""
    badges = build_roi_badges(snapshot)
    is_watched = snapshot.slug.lower() in {s.lower() for s in filters.watchlist_slugs}

    enriched: list[ChangeEvent] = []
    for ev in events:
        ev.roi_badges = badges
        if is_watched and ev.priority in {Priority.P2, Priority.P3}:
            ev.priority = Priority.P1
            if ev.title.startswith("[P2]") or ev.title.startswith("[P3]"):
                ev.title = "[P1]" + ev.title[4:]
        enriched.append(ev)
    return enriched
