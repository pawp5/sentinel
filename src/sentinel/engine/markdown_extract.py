from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

_GITHUB_URL_RE = re.compile(r"https?://github\.com/[^\s)\"'>\]]+")
_GITHUB_COMMIT_URL_RE = re.compile(
    r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:commit|tree|blob)/([0-9a-fA-F]{7,40})"
)
_SHA_TOKEN_RE = re.compile(r"\b[0-9a-fA-F]{7,40}\b")
_EVM_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]{40}\b")
_VERSION_TAG_RE = re.compile(r"\bv\d+\.\d+(?:\.\d+)?(?:-[A-Za-z0-9._-]+)?\b")


@dataclass
class ProseRefs:
    github_urls: set[str] = field(default_factory=set)
    commit_shas: set[str] = field(default_factory=set)
    evm_addresses: set[str] = field(default_factory=set)
    version_tags: set[str] = field(default_factory=set)


def normalize_prose(text: str) -> str:
    """Normalize whitespace/line-endings so formatting-only noise is ignored."""
    if not text:
        return ""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return collapsed.strip()


def extract_code_references(text: str) -> ProseRefs:
    """Extract GitHub URLs, commit SHAs, EVM addresses, and version tags from markdown."""
    refs = ProseRefs()
    if not text:
        return refs

    for m in _GITHUB_URL_RE.finditer(text):
        refs.github_urls.add(m.group(0).rstrip(".,;:"))

    for m in _EVM_ADDR_RE.finditer(text):
        refs.evm_addresses.add(m.group(0).lower())

    for m in _VERSION_TAG_RE.finditer(text):
        refs.version_tags.add(m.group(0))

    # Mask 0x40 addresses before scanning bare commit SHAs
    masked = _EVM_ADDR_RE.sub(" ", text)
    for m in _SHA_TOKEN_RE.finditer(masked):
        tok = m.group(0).lower()
        # Require at least one a-f letter AND one digit (or length >= 12) to avoid plain numbers/words
        has_alpha = any(c in "abcdef" for c in tok)
        has_digit = any(c.isdigit() for c in tok)
        if (has_alpha and has_digit) or len(tok) >= 12:
            refs.commit_shas.add(tok)

    return refs


def build_compact_unified_diff(old_text: str, new_text: str, max_lines: int = 28) -> str:
    """Return a clean, bounded unified diff snippet suitable for chat embeds."""
    old_norm = normalize_prose(old_text).splitlines()
    new_norm = normalize_prose(new_text).splitlines()
    diff_lines = list(
        difflib.unified_diff(
            old_norm,
            new_norm,
            fromfile="before",
            tofile="after",
            n=1,
            lineterm="",
        )
    )
    if not diff_lines:
        return ""
    # Skip ---/+++ file header lines for compact readability
    body = [ln for ln in diff_lines[2:]]
    if len(body) > max_lines:
        omitted = len(body) - max_lines
        body = body[:max_lines] + [f"... ({omitted} more diff lines)"]
    return "\n".join(body)


def find_repo_ref_replacements(old_text: str, new_text: str) -> list[str]:
    """Generate GitHub compare links if the same owner/repo bumped commit/tag ref."""
    old_refs: dict[str, set[str]] = {}
    new_refs: dict[str, set[str]] = {}

    for m in _GITHUB_COMMIT_URL_RE.finditer(old_text or ""):
        old_refs.setdefault(m.group(1), set()).add(m.group(2))
    for m in _GITHUB_COMMIT_URL_RE.finditer(new_text or ""):
        new_refs.setdefault(m.group(1), set()).add(m.group(2))

    links: list[str] = []
    for repo, old_set in old_refs.items():
        new_set = new_refs.get(repo, set())
        removed = sorted(old_set - new_set)
        added = sorted(new_set - old_set)
        if len(removed) == 1 and len(added) == 1:
            links.append(f"https://github.com/{repo}/compare/{removed[0]}...{added[0]}")
    return links
