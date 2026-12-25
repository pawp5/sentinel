from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class Priority(str, Enum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class EventType(str, Enum):
    NEW_PROGRAM = "NEW_PROGRAM"
    PROGRAM_REMOVED = "PROGRAM_REMOVED"
    PROGRAM_RESUMED = "PROGRAM_RESUMED"
    PROGRAM_PAUSED = "PROGRAM_PAUSED"
    COMPETITION_STATUS_CHANGED = "COMPETITION_STATUS_CHANGED"
    CODEBASE_ADDED = "CODEBASE_ADDED"
    CODEBASE_UPDATED = "CODEBASE_UPDATED"
    CODEBASE_REMOVED = "CODEBASE_REMOVED"
    ASSET_ADDED = "ASSET_ADDED"
    ASSET_URL_CHANGED = "ASSET_URL_CHANGED"
    ASSET_UPDATED = "ASSET_UPDATED"
    ASSET_REMOVED = "ASSET_REMOVED"
    SCOPE_PROSE_CODE_REF_CHANGED = "SCOPE_PROSE_CODE_REF_CHANGED"
    SCOPE_RULES_UPDATED = "SCOPE_RULES_UPDATED"
    KNOWN_ISSUES_UPDATED = "KNOWN_ISSUES_UPDATED"
    AUDIT_ADDED = "AUDIT_ADDED"
    REWARD_CHANGED = "REWARD_CHANGED"
    IMPACT_CHANGED = "IMPACT_CHANGED"
    GIT_SUBPATH_COMMIT = "GIT_SUBPATH_COMMIT"
    GIT_REPO_HEAD_CHANGED = "GIT_REPO_HEAD_CHANGED"
    GIT_NEW_RELEASE_OR_TAG = "GIT_NEW_RELEASE_OR_TAG"
    GIT_NEW_ORG_REPO = "GIT_NEW_ORG_REPO"
    ONCHAIN_PROXY_UPGRADED = "ONCHAIN_PROXY_UPGRADED"
    SYSTEM_HEALTH = "SYSTEM_HEALTH"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_dedupe_key(slug: str, event_type: EventType, fingerprint: Any) -> str:
    payload = json.dumps(
        {"slug": slug, "event_type": event_type.value, "fp": fingerprint},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AssetItem(BaseModel):
    id: str
    url: str
    type: str = ""
    description: str = ""
    revision: int = 0
    added_at: str | None = None
    is_safe_harbor: bool = False
    is_primacy_of_impact: bool = False
    fund: dict[str, Any] | float | str | None = None
    info: str | None = None


class CodebaseItem(BaseModel):
    id: str
    url: str
    title: str = ""
    description: str = ""


class RewardItem(BaseModel):
    key: str
    asset_type: str
    severity: str
    min_reward: float | None = None
    max_reward: float | None = None
    reward_model: str | None = None
    pct: float | None = None


class ImpactItem(BaseModel):
    key: str
    type: str
    severity: str
    title: str


class AuditItem(BaseModel):
    key: str
    url: str
    title: str = ""
    auditor: str = ""
    date: str = ""


class IndexEntry(BaseModel):
    platform: str = "immunefi"
    slug: str
    project: str = ""
    kind: str = "bug-bounty"
    url: str = ""
    updated_date: str | None = None
    paused_at: str | None = None
    max_bounty: float = 0.0
    audit_competition_status: str | None = None
    rewards_pool: float | None = None
    vault_balance: float | None = None
    evaluation_end_date: str | None = None
    end_date: str | None = None
    languages: list[str] = Field(default_factory=list)
    ecosystems: list[str] = Field(default_factory=list)
    program_types: list[str] = Field(default_factory=list)
    total_paid_amount: float | None = None
    median_response_minutes: float | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


class ProgramSnapshot(BaseModel):
    platform: str = "immunefi"
    slug: str
    project: str
    kind: str = "bug-bounty"
    url: str = ""
    launch_date: str | None = None
    updated_date: str | None = None
    end_date: str | None = None
    evaluation_end_date: str | None = None
    is_paused: bool = False
    paused_at: str | None = None
    audit_competition_status: str | None = None
    max_bounty: float = 0.0
    rewards_pool: float | None = None
    vault_balance: float | None = None
    kyc: bool = False
    invite_only: bool = False
    is_pay_to_submit: bool = False
    pay_to_submit_fee_usdc: float | None = None
    primacy: str | None = None
    is_safe_harbor_active: bool = False
    immunefi_standard: bool = False
    languages: list[str] = Field(default_factory=list)
    ecosystems: list[str] = Field(default_factory=list)
    program_types: list[str] = Field(default_factory=list)
    product_types: list[str] = Field(default_factory=list)
    project_types: list[str] = Field(default_factory=list)
    github_url: str | None = None
    website_url: str | None = None
    total_paid_amount: float | None = None
    median_response_minutes: float | None = None
    assets: list[AssetItem] = Field(default_factory=list)
    codebases: list[CodebaseItem] = Field(default_factory=list)
    assets_body_v2: str = ""
    known_issues: str = ""
    out_of_scope_and_rules: str = ""
    custom_out_of_scope: str = ""
    impacts_body: str = ""
    rewards_body: str = ""
    rewards: list[RewardItem] = Field(default_factory=list)
    impacts: list[ImpactItem] = Field(default_factory=list)
    audits: list[AuditItem] = Field(default_factory=list)
    source: str = "rsc"

    def canonical_hash(self) -> str:
        """Deterministic SHA-256 over normalized semantic fields."""
        data = self.model_dump(mode="json", exclude={"source"})
        encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class GitTarget(BaseModel):
    target_key: str
    kind: str  # "org" | "repo" | "subpath" | "pinned_ref"
    owner: str
    repo: str | None = None
    branch: str | None = None
    subpath: str | None = None
    pinned_ref: str | None = None
    source_url: str = ""


class EvmTarget(BaseModel):
    target_key: str
    chain: str
    address: str
    explorer_base: str
    source_url: str = ""


class ChangeEvent(BaseModel):
    platform: str = "immunefi"
    dedupe_key: str
    priority: Priority
    event_type: EventType
    slug: str
    project: str
    program_url: str
    title: str
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    diff_text: str | None = None
    links: list[tuple[str, str]] = Field(default_factory=list)
    roi_badges: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
