from __future__ import annotations

import asyncio
import json
from typing import Any

from sentinel.http_client import SentinelHttpClient
from sentinel.models import (
    AssetItem,
    AuditItem,
    CodebaseItem,
    ImpactItem,
    IndexEntry,
    ProgramSnapshot,
    RewardItem,
)

IMMUNEFI_BASE = "https://immunefi.com"
RSC_HEADERS = {"RSC": "1"}


class RscParseError(ValueError):
    """Raised when expected JSON markers are missing from Next.js RSC stream."""


def extract_rsc_bounties_index(rsc_text: str) -> list[dict[str, Any]]:
    """Locate `"bounties":[` in an RSC flight payload and raw_decode the JSON array."""
    for marker in ('"bounties":[{', '"bounties":[]'):
        idx = rsc_text.find(marker)
        if idx != -1:
            arr_start = rsc_text.find("[", idx)
            decoded, _ = json.JSONDecoder().raw_decode(rsc_text, arr_start)
            if isinstance(decoded, list):
                return decoded
    raise RscParseError("Could not find 'bounties' array in RSC index payload")


def extract_rsc_bounty_detail(rsc_text: str) -> dict[str, Any]:
    """Locate `{"bounty":{` in a /scope/ RSC flight payload and raw_decode the object."""
    idx = rsc_text.find('{"bounty":{')
    if idx == -1:
        raise RscParseError("Could not find '{\"bounty\":{' object in RSC scope payload")
    decoded, _ = json.JSONDecoder().raw_decode(rsc_text, idx)
    if not isinstance(decoded, dict) or not isinstance(decoded.get("bounty"), dict):
        raise RscParseError("Decoded RSC detail payload did not contain a bounty dict")
    return decoded["bounty"]


def _infer_kind(raw: dict[str, Any], default_kind: str = "bug-bounty") -> str:
    url = str(raw.get("url") or "")
    if "/audit-competition/" in url:
        return "audit-competition"
    if "/bug-bounty/" in url:
        return "bug-bounty"
    if raw.get("auditCompetitionStatus") or raw.get("rewardsPool") or raw.get("evaluationEndDate"):
        return "audit-competition"
    return default_kind


def _clean_str_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return sorted(out)


def _normalize_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def normalize_program_dict(
    raw: dict[str, Any],
    *,
    kind: str | None = None,
    index_entry: IndexEntry | None = None,
    source: str = "rsc",
) -> ProgramSnapshot:
    """Normalize either an RSC `bounty` dict or a `bounties.json` entry into ProgramSnapshot."""
    slug = str(raw.get("slug") or (index_entry.slug if index_entry else "")).strip()
    resolved_kind = kind or (index_entry.kind if index_entry else _infer_kind(raw))
    url_path = str(raw.get("url") or "").strip()
    if url_path.startswith("/"):
        full_url = f"{IMMUNEFI_BASE}{url_path}"
    elif url_path.startswith("http"):
        full_url = url_path
    else:
        full_url = f"{IMMUNEFI_BASE}/{resolved_kind}/{slug}/scope/"

    tags = raw.get("tags") if isinstance(raw.get("tags"), dict) else {}
    languages = _clean_str_list(raw.get("language") or tags.get("language"))
    ecosystems = _clean_str_list(raw.get("ecosystem") or tags.get("ecosystem"))
    program_types = _clean_str_list(raw.get("programType") or tags.get("programType"))
    product_types = _clean_str_list(raw.get("productType") or tags.get("productType"))
    project_types = _clean_str_list(raw.get("projectType") or tags.get("projectType"))

    if not languages and index_entry:
        languages = list(index_entry.languages)
    if not ecosystems and index_entry:
        ecosystems = list(index_entry.ecosystems)
    if not program_types and index_entry:
        program_types = list(index_entry.program_types)

    assets: list[AssetItem] = []
    for a in raw.get("assets") or []:
        if not isinstance(a, dict):
            continue
        assets.append(
            AssetItem(
                id=str(a.get("id") or a.get("url") or ""),
                url=str(a.get("url") or "").strip(),
                type=str(a.get("type") or "").strip(),
                description=str(a.get("description") or "").strip(),
                revision=int(a.get("revision") or 0),
                added_at=a.get("addedAt"),
                is_safe_harbor=bool(a.get("isSafeHarbor")),
                is_primacy_of_impact=bool(a.get("isPrimacyOfImpact")),
                fund=a.get("fund"),
                info=a.get("info"),
            )
        )
    assets.sort(key=lambda x: (x.id, x.url, x.type))

    codebases: list[CodebaseItem] = []
    for cb in raw.get("programCodebases") or []:
        if not isinstance(cb, dict):
            continue
        codebases.append(
            CodebaseItem(
                id=str(cb.get("id") or cb.get("url") or ""),
                url=str(cb.get("url") or "").strip(),
                title=str(cb.get("title") or "").strip(),
                description=str(cb.get("description") or "").strip(),
            )
        )
    codebases.sort(key=lambda x: (x.id, x.url))

    rewards: list[RewardItem] = []
    for r in raw.get("rewards") or []:
        if not isinstance(r, dict):
            continue
        asset_type = str(r.get("assetType") or "").strip()
        severity = str(r.get("severity") or "").strip().lower()
        primacy = str(r.get("primacy") or "none").strip()
        rewards.append(
            RewardItem(
                key=f"{asset_type}:{severity}:{primacy}",
                asset_type=asset_type,
                severity=severity,
                min_reward=_normalize_float(r.get("minReward")),
                max_reward=_normalize_float(r.get("maxReward")),
                reward_model=r.get("rewardModel"),
                pct=_normalize_float(r.get("rewardCalculationPercentage")),
            )
        )
    rewards.sort(key=lambda x: x.key)

    impacts: list[ImpactItem] = []
    for imp in raw.get("impacts") or []:
        if not isinstance(imp, dict):
            continue
        imp_type = str(imp.get("type") or "").strip()
        severity = str(imp.get("severity") or "").strip().lower()
        title = str(imp.get("title") or "").strip()
        key = str(imp.get("id") or f"{imp_type}:{severity}:{title.lower()}")
        impacts.append(ImpactItem(key=key, type=imp_type, severity=severity, title=title))
    impacts.sort(key=lambda x: (x.key, x.title))

    audits: list[AuditItem] = []
    for au in raw.get("audits") or []:
        if not isinstance(au, dict):
            continue
        au_url = str(au.get("url") or "").strip()
        au_title = str(au.get("title") or au.get("name") or "").strip()
        au_key = au_url or au_title.lower()
        if not au_key:
            continue
        audits.append(
            AuditItem(
                key=au_key,
                url=au_url,
                title=au_title,
                auditor=str(au.get("auditor") or "").strip(),
                date=str(au.get("date") or "").strip(),
            )
        )
    audits.sort(key=lambda x: x.key)

    paused_at = raw.get("pausedAt") or (index_entry.paused_at if index_entry else None)
    is_paused = bool(raw.get("isPaused")) or (paused_at is not None)

    perf = (
        raw.get("performanceMetrics")
        if isinstance(raw.get("performanceMetrics"), dict)
        else (index_entry.raw.get("performanceMetrics", {}) if index_entry else {})
    )
    total_paid = _normalize_float(
        perf.get("totalPaidAmount") if isinstance(perf, dict) else None
    )
    median_resp = _normalize_float(
        perf.get("medianResponseTimeInMinutes") if isinstance(perf, dict) else None
    )

    return ProgramSnapshot(
        slug=slug,
        project=str(raw.get("project") or (index_entry.project if index_entry else slug)).strip(),
        kind=resolved_kind,
        url=full_url,
        launch_date=raw.get("launchDate"),
        updated_date=raw.get("updatedDate") or (index_entry.updated_date if index_entry else None),
        end_date=raw.get("endDate") or (index_entry.end_date if index_entry else None),
        evaluation_end_date=raw.get("evaluationEndDate")
        or (index_entry.evaluation_end_date if index_entry else None),
        is_paused=is_paused,
        paused_at=paused_at,
        audit_competition_status=raw.get("auditCompetitionStatus")
        or (index_entry.audit_competition_status if index_entry else None),
        max_bounty=_normalize_float(raw.get("maxBounty"))
        or (index_entry.max_bounty if index_entry else 0.0)
        or 0.0,
        rewards_pool=_normalize_float(raw.get("rewardsPool"))
        or (index_entry.rewards_pool if index_entry else None),
        vault_balance=_normalize_float(raw.get("vaultBalance"))
        or (index_entry.vault_balance if index_entry else None),
        kyc=bool(raw.get("kyc")),
        invite_only=bool(raw.get("inviteOnly")),
        is_pay_to_submit=bool(raw.get("isPayToSubmit")),
        pay_to_submit_fee_usdc=_normalize_float(raw.get("payToSubmitFeeUsdc")),
        primacy=raw.get("primacy"),
        is_safe_harbor_active=bool(raw.get("isSafeHarborActive")),
        immunefi_standard=bool(raw.get("immunefiStandard")),
        languages=languages,
        ecosystems=ecosystems,
        program_types=program_types,
        product_types=product_types,
        project_types=project_types,
        github_url=(str(raw.get("githubUrl")).strip() if raw.get("githubUrl") else None),
        website_url=(str(raw.get("websiteUrl")).strip() if raw.get("websiteUrl") else None),
        total_paid_amount=total_paid,
        median_response_minutes=median_resp,
        assets=assets,
        codebases=codebases,
        assets_body_v2=str(raw.get("assetsBodyV2") or ""),
        known_issues=str(raw.get("knownIssues") or ""),
        out_of_scope_and_rules=str(raw.get("outOfScopeAndRules") or ""),
        custom_out_of_scope=str(raw.get("customOutOfScopeInformation") or ""),
        impacts_body=str(raw.get("impactsBody") or ""),
        rewards_body=str(raw.get("rewardsBody") or ""),
        rewards=rewards,
        impacts=impacts,
        audits=audits,
        source=source,
    )


def _to_index_entry(raw: dict[str, Any], default_kind: str) -> IndexEntry:
    kind = _infer_kind(raw, default_kind=default_kind)
    tags = raw.get("tags") if isinstance(raw.get("tags"), dict) else {}
    perf = raw.get("performanceMetrics") if isinstance(raw.get("performanceMetrics"), dict) else {}
    return IndexEntry(
        slug=str(raw.get("slug") or "").strip(),
        project=str(raw.get("project") or "").strip(),
        kind=kind,
        url=str(raw.get("url") or ""),
        updated_date=raw.get("updatedDate"),
        paused_at=raw.get("pausedAt"),
        max_bounty=_normalize_float(raw.get("maxBounty")) or 0.0,
        audit_competition_status=raw.get("auditCompetitionStatus"),
        rewards_pool=_normalize_float(raw.get("rewardsPool")),
        vault_balance=_normalize_float(raw.get("vaultBalance")),
        evaluation_end_date=raw.get("evaluationEndDate"),
        end_date=raw.get("endDate"),
        languages=_clean_str_list(tags.get("language")),
        ecosystems=_clean_str_list(tags.get("ecosystem")),
        program_types=_clean_str_list(tags.get("programType")),
        total_paid_amount=_normalize_float(perf.get("totalPaidAmount")),
        median_response_minutes=_normalize_float(perf.get("medianResponseTimeInMinutes")),
        raw=raw,
    )


async def fetch_live_index(client: SentinelHttpClient) -> list[IndexEntry]:
    """Fetch uncached live RSC indexes for /bug-bounty/ and /audit-competition/."""
    resp_bb, resp_ac = await asyncio.gather(
        client.get(f"{IMMUNEFI_BASE}/bug-bounty/", headers=RSC_HEADERS),
        client.get(f"{IMMUNEFI_BASE}/audit-competition/", headers=RSC_HEADERS),
    )
    resp_bb.raise_for_status()
    resp_ac.raise_for_status()

    raw_bb = extract_rsc_bounties_index(resp_bb.text)
    raw_ac = extract_rsc_bounties_index(resp_ac.text)

    by_slug: dict[str, IndexEntry] = {}
    for item in raw_bb:
        entry = _to_index_entry(item, default_kind="bug-bounty")
        if entry.slug:
            by_slug[entry.slug] = entry
    for item in raw_ac:
        entry = _to_index_entry(item, default_kind="audit-competition")
        if entry.slug:
            by_slug[entry.slug] = entry

    return list(by_slug.values())


async def fetch_program_detail_rsc(
    client: SentinelHttpClient,
    slug: str,
    kind: str = "bug-bounty",
    index_entry: IndexEntry | None = None,
) -> ProgramSnapshot:
    """Fetch uncached /<kind>/<slug>/scope/ RSC payload and normalize it."""
    url = f"{IMMUNEFI_BASE}/{kind}/{slug}/scope/"
    resp = await client.get(url, headers=RSC_HEADERS)
    resp.raise_for_status()
    bounty_raw = extract_rsc_bounty_detail(resp.text)
    return normalize_program_dict(
        bounty_raw, kind=kind, index_entry=index_entry, source="rsc"
    )
