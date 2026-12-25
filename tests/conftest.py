from __future__ import annotations

import pytest

from sentinel.models import AssetItem, CodebaseItem, ImpactItem, ProgramSnapshot, RewardItem


@pytest.fixture
def sample_snapshot() -> ProgramSnapshot:
    return ProgramSnapshot(
        slug="sbtc",
        project="sBTC",
        kind="bug-bounty",
        url="https://immunefi.com/bug-bounty/sbtc/scope/",
        launch_date="2026-07-02T13:59:00.000Z",
        updated_date="2026-12-23T09:14:56.999Z",
        is_paused=False,
        max_bounty=250000.0,
        kyc=True,
        is_pay_to_submit=True,
        pay_to_submit_fee_usdc=75.0,
        primacy="primacy_of_rules",
        languages=["Clarity", "Rust"],
        ecosystems=["Bitcoin", "Stacks"],
        program_types=["Blockchain/DLT", "Smart Contract"],
        github_url="https://github.com/stacks-sbtc/sbtc",
        assets=[
            AssetItem(
                id="100283",
                url="https://github.com/stacks-sbtc/sbtc/tree/main/contracts/contracts",
                type="smart_contract",
                description="The sBTC smart contracts",
                revision=0,
            ),
            AssetItem(
                id="100284",
                url="https://etherscan.io/address/0xd330145C17fB6EF2a21ACf1275Ce683A305F58BB",
                type="smart_contract",
                description="Bridge proxy",
                revision=0,
            ),
        ],
        codebases=[
            CodebaseItem(
                id="692",
                url="https://github.com/stacks-sbtc/sbtc",
                title="sBTC repository",
                description="sBTC repository",
            )
        ],
        assets_body_v2="Code in scope: https://github.com/stacks-sbtc/sbtc/commit/1111111abcdef1111111",
        known_issues="- Known issue A",
        out_of_scope_and_rules="- No DoS",
        rewards=[
            RewardItem(
                key="smart_contract:critical:none",
                asset_type="smart_contract",
                severity="critical",
                min_reward=25000.0,
                max_reward=250000.0,
            )
        ],
        impacts=[
            ImpactItem(
                key="3",
                type="smart_contract",
                severity="critical",
                title="Direct loss of funds",
            )
        ],
        source="rsc",
    )
