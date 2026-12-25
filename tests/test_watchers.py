from __future__ import annotations

import httpx
import pytest
import respx

from sentinel.http_client import SentinelHttpClient
from sentinel.ingest.evm_watcher import parse_slot_address, poll_evm_chain_targets
from sentinel.ingest.github_watcher import (
    poll_github_org_repos,
    poll_github_repos_graphql,
    poll_github_subpath_target,
)
from sentinel.models import EventType, EvmTarget, GitTarget, Priority


def test_parse_slot_address_validation() -> None:
    assert (
        parse_slot_address("0x0000000000000000000000001111111111111111111111111111111111111111")
        == "0x1111111111111111111111111111111111111111"
    )
    # Non-zero upper 12 bytes must be rejected
    assert (
        parse_slot_address("0x0000000000000000000000011111111111111111111111111111111111111111")
        is None
    )
    # Zero address must be rejected
    assert parse_slot_address("0x" + "0" * 64) is None


@pytest.mark.asyncio
async def test_evm_proxy_upgrade_detection() -> None:
    target = EvmTarget(
        target_key="evm:ethereum:0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        chain="ethereum",
        address="0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        explorer_base="https://etherscan.io",
    )
    stored = {
        target.target_key: {
            "slots": {"eip1967_impl": "0x1111111111111111111111111111111111111111"}
        }
    }
    slug_map = {
        target.target_key: [("derive-v3", "Derive v3", "https://immunefi.com/bug-bounty/derive-v3/scope/")]
    }

    with respx.mock() as mock:
        mock.post("https://rpc.example").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": "0x0000000000000000000000002222222222222222222222222222222222222222",
                    },
                    {"jsonrpc": "2.0", "id": 2, "result": "0x" + "0" * 64},
                    {"jsonrpc": "2.0", "id": 3, "result": "0x" + "0" * 64},
                    {"jsonrpc": "2.0", "id": 4, "result": "0x" + "0" * 64},
                ],
            )
        )
        async with SentinelHttpClient() as client:
            states, events = await poll_evm_chain_targets(
                client, "ethereum", "https://rpc.example", [target], stored, slug_map
            )

    assert len(events) == 1
    assert events[0].priority == Priority.P0
    assert events[0].event_type == EventType.ONCHAIN_PROXY_UPGRADED
    assert states[target.target_key]["slots"]["eip1967_impl"] == "0x2222222222222222222222222222222222222222"


@pytest.mark.asyncio
async def test_github_graphql_subpath_and_org_watchers() -> None:
    repo_target = GitTarget(
        target_key="git:repo:stacks-sbtc/sbtc",
        kind="repo",
        owner="stacks-sbtc",
        repo="sbtc",
    )
    sub_target = GitTarget(
        target_key="git:subpath:stacks-sbtc/sbtc:main:contracts",
        kind="subpath",
        owner="stacks-sbtc",
        repo="sbtc",
        branch="main",
        subpath="contracts",
    )
    org_target = GitTarget(
        target_key="git:org:stacks-sbtc",
        kind="org",
        owner="stacks-sbtc",
    )
    programs = [("sbtc", "sBTC", "https://immunefi.com/bug-bounty/sbtc/scope/")]

    with respx.mock() as mock:
        mock.post("https://api.github.com/graphql").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": {
                        "r0": {
                            "defaultBranchRef": {"name": "main", "target": {"oid": "bbbbbbb"}},
                            "refs": {"nodes": [{"name": "v2.0.0", "target": {"oid": "bbbbbbb"}}]},
                            "primaryLanguage": {"name": "Rust"},
                            "pushedAt": "2026-12-25T00:00:00Z",
                        }
                    }
                },
            )
        )
        mock.get("https://api.github.com/repos/stacks-sbtc/sbtc/commits").mock(
            return_value=httpx.Response(
                200,
                headers={"etag": '"e2"'},
                json=[{"sha": "newsha1234", "commit": {"message": "feat: new vault"}}],
            )
        )
        mock.get("https://api.github.com/repos/stacks-sbtc/sbtc/compare/oldsha1234...newsha1234").mock(
            return_value=httpx.Response(
                200,
                json={
                    "files": [
                        {"filename": "contracts/Vault.sol", "additions": 42, "deletions": 3}
                    ]
                },
            )
        )
        mock.get("https://api.github.com/users/stacks-sbtc/repos").mock(
            return_value=httpx.Response(
                200,
                headers={"etag": '"o2"'},
                json=[
                    {
                        "full_name": "stacks-sbtc/sbtc-bridge-v2",
                        "html_url": "https://github.com/stacks-sbtc/sbtc-bridge-v2",
                        "language": "Solidity",
                        "description": "New bridge",
                        "fork": False,
                    }
                ],
            )
        )

        async with SentinelHttpClient() as client:
            _, gql_events = await poll_github_repos_graphql(
                client,
                "ghp_fake",
                [repo_target],
                {repo_target.target_key: {"head_sha": "aaaaaaa", "latest_tag": "v1.0.0"}},
                {repo_target.target_key: programs},
            )
            _, _, sub_events = await poll_github_subpath_target(
                client,
                "ghp_fake",
                sub_target,
                '"e1"',
                {"head_sha": "oldsha1234"},
                programs,
            )
            _, _, org_events = await poll_github_org_repos(
                client,
                "ghp_fake",
                org_target,
                '"o1"',
                {"seen_repos": ["stacks-sbtc/sbtc"]},
                programs,
            )

    assert len(gql_events) == 1 and gql_events[0].event_type == EventType.GIT_NEW_RELEASE_OR_TAG
    assert len(sub_events) == 1 and sub_events[0].event_type == EventType.GIT_SUBPATH_COMMIT
    assert len(org_events) == 1 and org_events[0].event_type == EventType.GIT_NEW_ORG_REPO
