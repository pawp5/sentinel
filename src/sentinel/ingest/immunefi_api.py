from __future__ import annotations

import re

from sentinel.http_client import SentinelHttpClient
from sentinel.ingest.immunefi_rsc import IMMUNEFI_BASE, normalize_program_dict
from sentinel.models import ProgramSnapshot

PUBLIC_API_URL = f"{IMMUNEFI_BASE}/public-api/bounties.json"
SITEMAP_URL = f"{IMMUNEFI_BASE}/sitemap-dynamic.xml"

_SITEMAP_ENTRY_RE = re.compile(
    r"<url><loc>(https://immunefi\.com/(bug-bounty|audit-competition)/([^/]+)/[^<]*)</loc>"
    r"(?:<lastmod>([^<]+)</lastmod>)?",
    re.IGNORECASE,
)


async def fetch_public_api_catalog(
    client: SentinelHttpClient, etag: str | None = None
) -> tuple[str | None, list[ProgramSnapshot] | None]:
    """Fetch public-api/bounties.json using conditional ETag caching."""
    headers: dict[str, str] = {}
    if etag:
        headers["If-None-Match"] = etag

    resp = await client.get(PUBLIC_API_URL, headers=headers)
    if resp.status_code == 304:
        return etag, None
    resp.raise_for_status()

    new_etag = resp.headers.get("etag") or etag
    data = resp.json()
    if not isinstance(data, list):
        raise ValueError("Unexpected public-api/bounties.json response shape (expected list)")

    snapshots = [
        normalize_program_dict(item, source="public_api")
        for item in data
        if isinstance(item, dict) and item.get("slug")
    ]
    return new_etag, snapshots


async def fetch_sitemap_slugs(client: SentinelHttpClient) -> dict[str, tuple[str, str]]:
    """Fetch sitemap-dynamic.xml and return {slug: (kind, lastmod)}."""
    resp = await client.get(SITEMAP_URL)
    resp.raise_for_status()
    found: dict[str, tuple[str, str]] = {}
    for match in _SITEMAP_ENTRY_RE.finditer(resp.text):
        kind = match.group(2).lower()
        slug = match.group(3).strip()
        lastmod = (match.group(4) or "").strip()
        if slug and slug not in found:
            found[slug] = (kind, lastmod)
    return found
