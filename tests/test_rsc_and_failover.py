from __future__ import annotations

import json

import httpx
import pytest
import respx

from sentinel.config import SentinelConfig
from sentinel.http_client import SentinelHttpClient
from sentinel.ingest.immunefi_rsc import (
    RscParseError,
    extract_rsc_bounties_index,
    extract_rsc_bounty_detail,
)
from sentinel.runner import run_immunefi_tick
from sentinel.store.sqlite_wal import SentinelStore


def test_extract_rsc_bounties_index_and_detail() -> None:
    index_stream = (
        '1:I["abc"]\n'
        '9:["$","div",null,{"children":["$","$L52",null,{"tab":"bounties","bounties":'
        '[{"slug":"tetu","project":"Tetu","url":"/bug-bounty/tetu/information/",'
        '"updatedDate":"2026-12-04T13:00:00.000Z","pausedAt":null,"maxBounty":2000,'
        '"tags":{"programType":["Smart Contract"],"language":["Solidity"]}}]}]}]\n'
    )
    items = extract_rsc_bounties_index(index_stream)
    assert len(items) == 1
    assert items[0]["slug"] == "tetu"

    detail_stream = (
        '5e:T599,Some prose text\n'
        'c:["$","$L5d",null,{"bounty":{"slug":"tetu","project":"Tetu",'
        '"url":"/bug-bounty/tetu/information/","maxBounty":2000,"assets":[],'
        '"programCodebases":[{"id":304,"url":"https://github.com/tetu-io/tetu-contracts",'
        '"title":"Tetu Smart Contracts","description":"Program Smart Contracts"}]}}]\n'
    )
    bounty = extract_rsc_bounty_detail(detail_stream)
    assert bounty["slug"] == "tetu"
    assert len(bounty["programCodebases"]) == 1


def test_rsc_parse_error_on_missing_marker() -> None:
    with pytest.raises(RscParseError):
        extract_rsc_bounties_index("<html>unexpected markup</html>")


@pytest.mark.asyncio
async def test_rsc_failover_preserves_codebases(tmp_path) -> None:
    db_path = tmp_path / "test.db"
    cfg = SentinelConfig(database_path=str(db_path))

    with SentinelStore(db_path) as store:
        # Seed tetu with RSC programCodebases
        from sentinel.ingest.immunefi_rsc import normalize_program_dict

        tetu_rsc = normalize_program_dict(
            {
                "slug": "tetu",
                "project": "Tetu",
                "url": "/bug-bounty/tetu/scope/",
                "updatedDate": "2026-12-01T00:00:00.000Z",
                "maxBounty": 2000,
                "programType": ["Smart Contract"],
                "assets": [],
                "programCodebases": [
                    {"id": "304", "url": "https://github.com/tetu-io/tetu-contracts", "title": "Tetu"}
                ],
            },
            source="rsc",
        )
        store.commit_program_update(tetu_rsc, [], [], [], enqueue_alerts=False)

        with respx.mock(assert_all_called=False) as mock:
            mock.get("https://immunefi.com/bug-bounty/").mock(
                return_value=httpx.Response(200, text="broken rsc")
            )
            mock.get("https://immunefi.com/audit-competition/").mock(
                return_value=httpx.Response(200, text="broken rsc")
            )
            mock.get("https://immunefi.com/public-api/bounties.json").mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        {
                            "slug": "tetu",
                            "project": "Tetu",
                            "updatedDate": "2026-12-01T00:00:00.000Z",
                            "maxBounty": 2000,
                            "programType": ["Smart Contract"],
                            "assets": [],
                        }
                    ],
                    headers={"etag": '"v1"'},
                )
            )
            mock.get("https://immunefi.com/sitemap-dynamic.xml").mock(
                return_value=httpx.Response(200, text="<urlset></urlset>")
            )

            async with SentinelHttpClient() as client:
                rep = await run_immunefi_tick(store, cfg, client=client)

            assert rep.source == "public_api"
            after = store.get_program("tetu")
            assert after is not None
            # Crucial: RSC codebases must NOT be wiped during public_api failover
            assert len(after.codebases) == 1
            assert after.codebases[0].url == "https://github.com/tetu-io/tetu-contracts"
            assert json.loads(json.dumps(len(after.codebases))) == 1
