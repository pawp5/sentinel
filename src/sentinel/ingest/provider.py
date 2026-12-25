from __future__ import annotations

from typing import Protocol

from sentinel.http_client import SentinelHttpClient
from sentinel.ingest.immunefi_rsc import fetch_live_index, fetch_program_detail_rsc
from sentinel.models import IndexEntry, ProgramSnapshot


class BountyProvider(Protocol):
    """Protocol for bounty/audit-competition platform ingestion adapters."""

    platform: str

    async def fetch_index(self, client: SentinelHttpClient) -> list[IndexEntry]:
        ...

    async def fetch_detail(
        self, client: SentinelHttpClient, entry: IndexEntry
    ) -> ProgramSnapshot:
        ...


class ImmunefiProvider:
    """Default BountyProvider implementation for Immunefi."""

    platform: str = "immunefi"

    async def fetch_index(self, client: SentinelHttpClient) -> list[IndexEntry]:
        return await fetch_live_index(client)

    async def fetch_detail(
        self, client: SentinelHttpClient, entry: IndexEntry
    ) -> ProgramSnapshot:
        return await fetch_program_detail_rsc(
            client, entry.slug, kind=entry.kind, index_entry=entry
        )
