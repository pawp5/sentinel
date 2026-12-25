from __future__ import annotations

import re
from typing import Any

from sentinel.http_client import SentinelHttpClient
from sentinel.models import ChangeEvent, EventType, GitTarget, Priority, make_dedupe_key

GITHUB_API_BASE = "https://api.github.com"
GITHUB_GRAPHQL_URL = f"{GITHUB_API_BASE}/graphql"

CODE_FILE_EXTENSIONS = (
    ".sol",
    ".vy",
    ".rs",
    ".move",
    ".go",
    ".cairo",
    ".circom",
    ".noir",
    ".nr",
    ".fc",
    ".func",
    ".tact",
    ".clar",
    ".ts",
    ".js",
    ".py",
    ".c",
    ".cpp",
    ".h",
)

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _gh_headers(token: str, etag: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if etag:
        headers["If-None-Match"] = etag
    return headers


def _is_code_file(filename: str) -> bool:
    low = filename.lower()
    return low.endswith(CODE_FILE_EXTENSIONS)


async def poll_github_repos_graphql(
    client: SentinelHttpClient,
    token: str,
    targets: list[GitTarget],
    stored_states: dict[str, dict[str, Any]],
    slug_map: dict[str, list[tuple[str, str, str]]],
    *,
    seed_only: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[ChangeEvent]]:
    """Batch-query up to 35 GitHub repo targets in a single GraphQL request."""
    valid = [
        t
        for t in targets
        if t.kind == "repo"
        and t.repo
        and _SAFE_IDENT_RE.match(t.owner)
        and _SAFE_IDENT_RE.match(t.repo)
    ]
    if not valid or not token:
        return {}, []

    updated_states: dict[str, dict[str, Any]] = {}
    events: list[ChangeEvent] = []

    for chunk_start in range(0, len(valid), 35):
        chunk = valid[chunk_start : chunk_start + 35]
        alias_blocks: list[str] = []
        alias_to_target: dict[str, GitTarget] = {}
        for idx, target in enumerate(chunk):
            alias = f"r{idx}"
            alias_to_target[alias] = target
            owner_q = target.owner.replace('"', "")
            repo_q = (target.repo or "").replace('"', "")
            alias_blocks.append(
                f'{alias}: repository(owner: "{owner_q}", name: "{repo_q}") {{ '
                f"defaultBranchRef {{ name target {{ oid }} }} "
                f'refs(refPrefix: "refs/tags/", first: 1, orderBy: {{field: TAG_COMMIT_DATE, direction: DESC}}) {{ '
                f"nodes {{ name target {{ oid }} }} }} "
                f"primaryLanguage {{ name }} pushedAt }}"
            )

        query = "query { " + " ".join(alias_blocks) + " }"
        resp = await client.post(
            GITHUB_GRAPHQL_URL,
            headers=_gh_headers(token),
            json_body={"query": query},
        )
        if resp.status_code != 200:
            continue
        payload = resp.json()
        data = payload.get("data") or {}
        for alias, target in alias_to_target.items():
            repo_node = data.get(alias)
            if not isinstance(repo_node, dict):
                continue
            default_ref = repo_node.get("defaultBranchRef") or {}
            branch_name = default_ref.get("name") or target.branch or "main"
            head_sha = ((default_ref.get("target") or {}).get("oid")) or ""
            tag_nodes = (repo_node.get("refs") or {}).get("nodes") or []
            latest_tag = tag_nodes[0].get("name") if tag_nodes else ""

            prev = stored_states.get(target.target_key)
            new_state = {
                "head_sha": head_sha,
                "branch": branch_name,
                "latest_tag": latest_tag,
                "language": (repo_node.get("primaryLanguage") or {}).get("name") or "",
            }
            updated_states[target.target_key] = new_state

            if seed_only or prev is None:
                continue

            old_sha = prev.get("head_sha") or ""
            old_tag = prev.get("latest_tag") or ""
            programs = slug_map.get(target.target_key, [])
            if not programs:
                continue

            primary_slug, primary_project, primary_url = programs[0]
            if latest_tag and old_tag and latest_tag != old_tag:
                events.append(
                    ChangeEvent(
                        dedupe_key=make_dedupe_key(
                            primary_slug,
                            EventType.GIT_NEW_RELEASE_OR_TAG,
                            f"{target.owner}/{target.repo}:{latest_tag}",
                        ),
                        priority=Priority.P1,
                        event_type=EventType.GIT_NEW_RELEASE_OR_TAG,
                        slug=primary_slug,
                        project=primary_project,
                        program_url=primary_url,
                        title=f"[P1] {primary_project} — New Git Tag {latest_tag}",
                        summary=(
                            f"Repository `{target.owner}/{target.repo}` published tag "
                            f"`{latest_tag}` (previous: `{old_tag}`)."
                        ),
                        details={
                            "repo": f"{target.owner}/{target.repo}",
                            "old_tag": old_tag,
                            "new_tag": latest_tag,
                            "affected_programs": [s for s, _, _ in programs],
                        },
                        links=[
                            (
                                f"Compare {old_tag}...{latest_tag}",
                                f"https://github.com/{target.owner}/{target.repo}/compare/{old_tag}...{latest_tag}",
                            ),
                            ("Scope", primary_url),
                        ],
                    )
                )
            elif head_sha and old_sha and head_sha != old_sha:
                events.append(
                    ChangeEvent(
                        dedupe_key=make_dedupe_key(
                            primary_slug,
                            EventType.GIT_REPO_HEAD_CHANGED,
                            f"{target.owner}/{target.repo}:{old_sha[:12]}..{head_sha[:12]}",
                        ),
                        priority=Priority.P1,
                        event_type=EventType.GIT_REPO_HEAD_CHANGED,
                        slug=primary_slug,
                        project=primary_project,
                        program_url=primary_url,
                        title=f"[P1] {primary_project} — New Commits on {target.owner}/{target.repo}",
                        summary=(
                            f"Branch `{branch_name}` updated from `{old_sha[:7]}` to `{head_sha[:7]}`."
                        ),
                        details={
                            "repo": f"{target.owner}/{target.repo}",
                            "branch": branch_name,
                            "old_sha": old_sha,
                            "new_sha": head_sha,
                            "affected_programs": [s for s, _, _ in programs],
                        },
                        links=[
                            (
                                "Compare Diff",
                                f"https://github.com/{target.owner}/{target.repo}/compare/{old_sha[:12]}...{head_sha[:12]}",
                            ),
                            ("Scope", primary_url),
                        ],
                    )
                )

    return updated_states, events


async def poll_github_subpath_target(
    client: SentinelHttpClient,
    token: str,
    target: GitTarget,
    prev_etag: str | None,
    prev_state: dict[str, Any] | None,
    programs: list[tuple[str, str, str]],
    *,
    seed_only: bool = False,
) -> tuple[str | None, dict[str, Any] | None, list[ChangeEvent]]:
    """Poll a monorepo subpath using conditional ETag + compare API."""
    if not target.repo or not target.subpath:
        return prev_etag, prev_state, []

    url = f"{GITHUB_API_BASE}/repos/{target.owner}/{target.repo}/commits"
    params: dict[str, str | int] = {"path": target.subpath, "per_page": 1}
    if target.branch:
        params["sha"] = target.branch

    resp = await client.get(
        url, headers=_gh_headers(token, prev_etag), params=params, max_retries=0
    )
    if resp.status_code == 304:
        return prev_etag, prev_state, []
    if resp.status_code in {403, 429}:
        raise RuntimeError(f"GitHub rate limit ({resp.status_code})")
    if resp.status_code != 200:
        return prev_etag, prev_state, []

    new_etag = resp.headers.get("etag") or prev_etag
    commits = resp.json()
    if not isinstance(commits, list) or not commits:
        return new_etag, prev_state, []

    head = commits[0]
    new_sha = str(head.get("sha") or "")
    commit_msg = ((head.get("commit") or {}).get("message") or "").splitlines()[0][:120]
    new_state = {"head_sha": new_sha, "message": commit_msg}

    if seed_only or prev_state is None or not new_sha:
        return new_etag, new_state, []

    old_sha = str(prev_state.get("head_sha") or "")
    if not old_sha or old_sha == new_sha or not programs:
        return new_etag, new_state, []

    # Compare old_sha...new_sha to filter out non-code changes (e.g. README-only edits)
    compare_url = (
        f"{GITHUB_API_BASE}/repos/{target.owner}/{target.repo}/compare/{old_sha}...{new_sha}"
    )
    comp_resp = await client.get(compare_url, headers=_gh_headers(token))
    code_files: list[str] = []
    total_add = 0
    total_del = 0
    if comp_resp.status_code == 200:
        comp_data = comp_resp.json()
        for f in comp_data.get("files") or []:
            fname = str(f.get("filename") or "")
            if fname.startswith(target.subpath.rstrip("/") + "/") or fname == target.subpath:
                if _is_code_file(fname):
                    code_files.append(fname)
                    total_add += int(f.get("additions") or 0)
                    total_del += int(f.get("deletions") or 0)
        if not code_files:
            # Non-code change inside subpath; update SHA silently without spamming
            return new_etag, new_state, []

    primary_slug, primary_project, primary_url = programs[0]
    ev = ChangeEvent(
        dedupe_key=make_dedupe_key(
            primary_slug,
            EventType.GIT_SUBPATH_COMMIT,
            f"{target.target_key}:{old_sha[:12]}..{new_sha[:12]}",
        ),
        priority=Priority.P1,
        event_type=EventType.GIT_SUBPATH_COMMIT,
        slug=primary_slug,
        project=primary_project,
        program_url=primary_url,
        title=f"[P1] {primary_project} — In-Scope Path Updated ({target.subpath})",
        summary=(
            f"`{target.owner}/{target.repo}` path `{target.subpath}` updated "
            f"(`{old_sha[:7]}` → `{new_sha[:7]}`): {commit_msg}"
        ),
        details={
            "repo": f"{target.owner}/{target.repo}",
            "subpath": target.subpath,
            "code_files_changed": len(code_files),
            "sample_files": code_files[:8],
            "additions": total_add,
            "deletions": total_del,
        },
        links=[
            (
                "Compare Diff",
                f"https://github.com/{target.owner}/{target.repo}/compare/{old_sha[:12]}...{new_sha[:12]}",
            ),
            ("Scope", primary_url),
        ],
    )
    return new_etag, new_state, [ev]


async def poll_github_org_repos(
    client: SentinelHttpClient,
    token: str,
    target: GitTarget,
    prev_etag: str | None,
    prev_state: dict[str, Any] | None,
    programs: list[tuple[str, str, str]],
    *,
    seed_only: bool = False,
) -> tuple[str | None, dict[str, Any] | None, list[ChangeEvent]]:
    """Watch a protocol's GitHub org/user for newly created public repositories."""
    url = f"{GITHUB_API_BASE}/users/{target.owner}/repos"
    params: dict[str, str | int] = {"sort": "created", "direction": "desc", "per_page": 10}
    resp = await client.get(
        url, headers=_gh_headers(token, prev_etag), params=params, max_retries=0
    )
    if resp.status_code == 304:
        return prev_etag, prev_state, []
    if resp.status_code in {403, 429}:
        raise RuntimeError(f"GitHub rate limit ({resp.status_code})")
    if resp.status_code != 200:
        return prev_etag, prev_state, []

    new_etag = resp.headers.get("etag") or prev_etag
    repos = resp.json()
    if not isinstance(repos, list):
        return new_etag, prev_state, []

    current_names = [str(r.get("full_name") or "") for r in repos if r.get("full_name")]
    seen_set = set(prev_state.get("seen_repos") or []) if prev_state else set()
    merged_seen = sorted(seen_set | set(current_names))[-100:]
    new_state = {"seen_repos": merged_seen}

    if seed_only or prev_state is None or not programs:
        return new_etag, new_state, []

    events: list[ChangeEvent] = []
    primary_slug, primary_project, primary_url = programs[0]
    for r in repos:
        full_name = str(r.get("full_name") or "")
        if not full_name or full_name in seen_set or r.get("fork"):
            continue
        html_url = str(r.get("html_url") or f"https://github.com/{full_name}")
        lang = str(r.get("language") or "Unknown")
        desc = str(r.get("description") or "").strip()
        events.append(
            ChangeEvent(
                dedupe_key=make_dedupe_key(
                    primary_slug, EventType.GIT_NEW_ORG_REPO, full_name.lower()
                ),
                priority=Priority.P1,
                event_type=EventType.GIT_NEW_ORG_REPO,
                slug=primary_slug,
                project=primary_project,
                program_url=primary_url,
                title=f"[P1] {primary_project} — New Public Repo {full_name}",
                summary=(
                    f"Tracked GitHub org `{target.owner}` created new public repository "
                    f"`{full_name}` (Language: `{lang}`)." + (f" {desc}" if desc else "")
                ),
                details={
                    "repo": full_name,
                    "language": lang,
                    "affected_programs": [s for s, _, _ in programs],
                },
                links=[("Repository", html_url), ("Scope", primary_url)],
            )
        )
    return new_etag, new_state, events
