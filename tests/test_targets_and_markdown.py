from __future__ import annotations

from sentinel.engine.markdown_extract import (
    build_compact_unified_diff,
    extract_code_references,
    find_repo_ref_replacements,
)
from sentinel.ingest.targets import (
    extract_program_targets,
    parse_evm_explorer_url,
    parse_github_url,
)


def test_parse_github_url_variants() -> None:
    t_org = parse_github_url("https://github.com/tetu-io")
    assert t_org and t_org.kind == "org" and t_org.owner == "tetu-io"

    t_repo = parse_github_url("https://github.com/stacks-sbtc/sbtc.git")
    assert t_repo and t_repo.kind == "repo" and t_repo.repo == "sbtc"

    t_sub = parse_github_url("https://github.com/stacks-sbtc/sbtc/tree/main/contracts/contracts")
    assert (
        t_sub
        and t_sub.kind == "subpath"
        and t_sub.branch == "main"
        and t_sub.subpath == "contracts/contracts"
    )

    t_pin = parse_github_url("https://github.com/org/repo/blob/deadbeef1234/src/Vault.sol")
    assert t_pin and t_pin.kind == "pinned_ref" and t_pin.pinned_ref == "deadbeef1234"

    assert parse_github_url("https://github.com/org/repo/issues/12") is None
    assert parse_github_url("https://github.com/org/repo/blob/main/audit.pdf") is None


def test_parse_evm_explorer_url() -> None:
    e1 = parse_evm_explorer_url("https://arbiscan.io/address/0xAbCdEf1234567890AbCdEf1234567890AbCdEf12")
    assert e1 is not None
    assert e1.chain == "arbitrum"
    assert e1.address == "0xabcdef1234567890abcdef1234567890abcdef12"

    e2 = parse_evm_explorer_url("https://basescan.org/address/0x1111111111111111111111111111111111111111#code")
    assert e2 is not None and e2.chain == "base"


def test_extract_program_targets(sample_snapshot) -> None:
    git_targets, evm_targets = extract_program_targets(sample_snapshot)
    kinds = {t.kind for t in git_targets}
    assert {"org", "repo", "subpath"}.issubset(kinds)
    assert len(evm_targets) == 1
    assert evm_targets[0].chain == "ethereum"


def test_markdown_extract_and_compare_link() -> None:
    old_md = "Repo: https://github.com/foo/bar/commit/1111111abcdef\nTag: v1.0.0\n0x1111111111111111111111111111111111111111"
    new_md = "Repo: https://github.com/foo/bar/commit/2222222abcdef\nTag: v1.1.0\n0x1111111111111111111111111111111111111111"

    refs_old = extract_code_references(old_md)
    refs_new = extract_code_references(new_md)
    assert "1111111abcdef" in refs_old.commit_shas
    assert "2222222abcdef" in refs_new.commit_shas
    assert "v1.1.0" in (refs_new.version_tags - refs_old.version_tags)
    # 0x40 EVM address must NOT leak into commit_shas
    assert not any(s.startswith("1111111111111111") for s in refs_old.commit_shas)

    compares = find_repo_ref_replacements(old_md, new_md)
    assert compares == ["https://github.com/foo/bar/compare/1111111abcdef...2222222abcdef"]

    diff = build_compact_unified_diff(old_md, new_md)
    assert "-Repo:" in diff and "+Repo:" in diff
