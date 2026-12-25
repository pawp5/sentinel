from __future__ import annotations

import re
from urllib.parse import urlparse

from sentinel.models import EvmTarget, GitTarget, ProgramSnapshot

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_GITHUB_URL_IN_TEXT_RE = re.compile(
    r"https?://github\.com/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+(?:/(?:tree|blob)/[^\s)\"'>\]]+)?)?"
)
_EVM_EXPLORER_IN_TEXT_RE = re.compile(
    r"https?://([A-Za-z0-9.-]+)/address/(0x[0-9a-fA-F]{40})"
)

EXPLORER_CHAIN_MAP: dict[str, str] = {
    "etherscan.io": "ethereum",
    "www.etherscan.io": "ethereum",
    "arbiscan.io": "arbitrum",
    "www.arbiscan.io": "arbitrum",
    "optimistic.etherscan.io": "optimism",
    "basescan.org": "base",
    "www.basescan.org": "base",
    "polygonscan.com": "polygon",
    "www.polygonscan.com": "polygon",
    "bscscan.com": "bsc",
    "www.bscscan.com": "bsc",
    "snowtrace.io": "avalanche",
    "www.snowtrace.io": "avalanche",
    "subnets.avax.network": "avalanche",
    "blastscan.io": "blast",
    "scrollscan.com": "scroll",
    "lineascan.build": "linea",
    "gnosisscan.io": "gnosis",
}

_IGNORED_GITHUB_SECTIONS = {
    "issues",
    "pulls",
    "releases",
    "security",
    "actions",
    "wiki",
    "discussions",
    "commits",
    "compare",
    "graphs",
    "pulse",
    "stargazers",
}


def parse_github_url(raw_url: str) -> GitTarget | None:
    """Parse a GitHub URL into a canonical GitTarget (org, repo, subpath, or pinned_ref)."""
    cleaned = raw_url.strip().rstrip(".,;:)")
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        return None

    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None

    owner = parts[0]
    if owner.lower() in {"orgs", "users", "topics", "search", "explore", "marketplace"}:
        return None

    if len(parts) == 1:
        return GitTarget(
            target_key=f"git:org:{owner.lower()}",
            kind="org",
            owner=owner,
            source_url=cleaned,
        )

    repo = parts[1].removesuffix(".git")
    if len(parts) == 2:
        return GitTarget(
            target_key=f"git:repo:{owner.lower()}/{repo.lower()}",
            kind="repo",
            owner=owner,
            repo=repo,
            source_url=cleaned,
        )

    section = parts[2].lower()
    if section in _IGNORED_GITHUB_SECTIONS:
        return None

    if section in {"tree", "blob"} and len(parts) >= 4:
        ref = parts[3]
        subpath = "/".join(parts[4:]) if len(parts) > 4 else ""
        if subpath.lower().endswith(".pdf"):
            return None
        if _SHA_RE.match(ref):
            return GitTarget(
                target_key=f"git:pinned:{owner.lower()}/{repo.lower()}@{ref.lower()}",
                kind="pinned_ref",
                owner=owner,
                repo=repo,
                pinned_ref=ref,
                subpath=subpath or None,
                source_url=cleaned,
            )
        if subpath:
            return GitTarget(
                target_key=f"git:subpath:{owner.lower()}/{repo.lower()}:{ref}:{subpath}",
                kind="subpath",
                owner=owner,
                repo=repo,
                branch=ref,
                subpath=subpath,
                source_url=cleaned,
            )
        return GitTarget(
            target_key=f"git:repo:{owner.lower()}/{repo.lower()}:{ref}",
            kind="repo",
            owner=owner,
            repo=repo,
            branch=ref,
            source_url=cleaned,
        )

    return GitTarget(
        target_key=f"git:repo:{owner.lower()}/{repo.lower()}",
        kind="repo",
        owner=owner,
        repo=repo,
        source_url=cleaned,
    )


def parse_evm_explorer_url(raw_url: str) -> EvmTarget | None:
    """Parse an EVM block explorer /address/0x... URL into an EvmTarget."""
    match = _EVM_EXPLORER_IN_TEXT_RE.search(raw_url.strip())
    if not match:
        return None
    host = match.group(1).lower()
    chain = EXPLORER_CHAIN_MAP.get(host)
    if not chain:
        return None
    address = match.group(2).lower()
    return EvmTarget(
        target_key=f"evm:{chain}:{address}",
        chain=chain,
        address=address,
        explorer_base=f"https://{host}",
        source_url=raw_url.strip(),
    )


def extract_program_targets(
    snapshot: ProgramSnapshot,
) -> tuple[list[GitTarget], list[EvmTarget]]:
    """Extract deduplicated GitTargets and EvmTargets from a ProgramSnapshot."""
    git_map: dict[str, GitTarget] = {}
    evm_map: dict[str, EvmTarget] = {}

    candidate_urls: list[str] = []
    if snapshot.github_url:
        candidate_urls.append(snapshot.github_url)
    for cb in snapshot.codebases:
        if cb.url:
            candidate_urls.append(cb.url)
    for asset in snapshot.assets:
        if asset.url:
            candidate_urls.append(asset.url)

    for m in _GITHUB_URL_IN_TEXT_RE.finditer(snapshot.assets_body_v2):
        candidate_urls.append(m.group(0))
    for m in _EVM_EXPLORER_IN_TEXT_RE.finditer(snapshot.assets_body_v2):
        candidate_urls.append(m.group(0))

    for url in candidate_urls:
        if gt := parse_github_url(url):
            git_map.setdefault(gt.target_key, gt)
            # Also track the parent org/user for brand-new repository detection
            org_key = f"git:org:{gt.owner.lower()}"
            git_map.setdefault(
                org_key,
                GitTarget(
                    target_key=org_key,
                    kind="org",
                    owner=gt.owner,
                    source_url=f"https://github.com/{gt.owner}",
                ),
            )
        elif et := parse_evm_explorer_url(url):
            evm_map.setdefault(et.target_key, et)

    return list(git_map.values()), list(evm_map.values())
