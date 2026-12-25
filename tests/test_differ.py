from __future__ import annotations

from sentinel.engine.differ import diff_programs
from sentinel.models import AssetItem, CodebaseItem, EventType, ImpactItem, Priority


def test_new_program_event(sample_snapshot) -> None:
    events = diff_programs(None, sample_snapshot)
    assert len(events) == 1
    assert events[0].priority == Priority.P0
    assert events[0].event_type == EventType.NEW_PROGRAM


def test_array_shuffling_produces_zero_events(sample_snapshot) -> None:
    shuffled = sample_snapshot.model_copy(deep=True)
    shuffled.assets.reverse()
    shuffled.rewards.reverse()
    shuffled.impacts.reverse()
    assert diff_programs(sample_snapshot, shuffled) == []


def test_codebase_asset_url_swap_and_prose_refs(sample_snapshot) -> None:
    updated = sample_snapshot.model_copy(deep=True)
    updated.codebases.append(
        CodebaseItem(
            id="999",
            url="https://github.com/stacks-sbtc/sbtc-v2",
            title="sBTC v2",
        )
    )
    updated.assets[0] = AssetItem(
        id="100283",
        url="https://github.com/stacks-sbtc/sbtc-v2/tree/main/contracts",
        type="smart_contract",
        description="Updated contracts",
        revision=1,
    )
    updated.assets.append(
        AssetItem(
            id="100999",
            url="https://etherscan.io/address/0x9999999999999999999999999999999999999999",
            type="smart_contract",
        )
    )
    updated.assets_body_v2 = (
        "Code in scope: https://github.com/stacks-sbtc/sbtc/commit/2222222abcdef2222222"
    )
    updated.known_issues = "- Known issue A\n- Known issue B (newly added)"
    updated.max_bounty = 500000.0
    updated.impacts.append(
        ImpactItem(key="99", type="smart_contract", severity="high", title="Temporary freeze")
    )

    events = diff_programs(sample_snapshot, updated)
    by_type = {e.event_type: e for e in events}

    assert by_type[EventType.CODEBASE_ADDED].priority == Priority.P0
    assert by_type[EventType.ASSET_ADDED].priority == Priority.P0
    assert by_type[EventType.ASSET_URL_CHANGED].priority == Priority.P0
    assert by_type[EventType.SCOPE_PROSE_CODE_REF_CHANGED].priority == Priority.P1
    assert any(
        "compare/1111111abcdef1111111...2222222abcdef2222222" in u
        for _, u in by_type[EventType.SCOPE_PROSE_CODE_REF_CHANGED].links
    )
    assert by_type[EventType.KNOWN_ISSUES_UPDATED].priority == Priority.P2
    assert by_type[EventType.REWARD_CHANGED].priority == Priority.P0
    assert by_type[EventType.IMPACT_CHANGED].priority == Priority.P1
