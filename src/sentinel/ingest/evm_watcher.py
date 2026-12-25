from __future__ import annotations

from typing import Any

from sentinel.http_client import SentinelHttpClient
from sentinel.models import ChangeEvent, EventType, EvmTarget, Priority, make_dedupe_key

PROXY_SLOTS: tuple[tuple[str, str], ...] = (
    (
        "eip1967_impl",
        "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc",
    ),
    (
        "eip1967_beacon",
        "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50",
    ),
    (
        "eip1822_uups",
        "0xc5f16f0fcc639fa48a6947836d9850f504798523bf8c9a3a87d5876cf622bcf7",
    ),
    (
        "oz_legacy_impl",
        "0x7050c9e0f4ca769c69bd3a8ef740bc37934f8e2c036e5a723fd8ee048ed3f8c3",
    ),
)

ZERO_ADDRESS = "0x" + "0" * 40


def parse_slot_address(hex_word: Any) -> str | None:
    """Extract a 20-byte EVM address from a 32-byte eth_getStorageAt hex word."""
    if not isinstance(hex_word, str) or not hex_word.startswith("0x"):
        return None
    body = hex_word[2:].lower().zfill(64)
    if len(body) != 64:
        return None
    # Upper 12 bytes (24 hex chars) must be zero to avoid misreading packed storage
    if body[:24] != "0" * 24:
        return None
    addr = "0x" + body[24:]
    if addr == ZERO_ADDRESS:
        return None
    return addr


async def poll_evm_chain_targets(
    client: SentinelHttpClient,
    chain: str,
    rpc_url: str,
    targets: list[EvmTarget],
    stored_states: dict[str, dict[str, Any]],
    slug_map: dict[str, list[tuple[str, str, str]]],
    *,
    seed_only: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[ChangeEvent]]:
    """Batch-read proxy implementation slots for all tracked contracts on one EVM chain."""
    if not rpc_url or not targets:
        return {}, []

    updated_states: dict[str, dict[str, Any]] = {}
    events: list[ChangeEvent] = []

    # 10 contracts x 4 slots = 40 JSON-RPC requests per HTTP batch
    for start in range(0, len(targets), 10):
        chunk = targets[start : start + 10]
        batch_req: list[dict[str, Any]] = []
        id_lookup: dict[int, tuple[EvmTarget, str]] = {}
        req_id = 1
        for target in chunk:
            for slot_name, slot_hex in PROXY_SLOTS:
                batch_req.append(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "eth_getStorageAt",
                        "params": [target.address, slot_hex, "latest"],
                    }
                )
                id_lookup[req_id] = (target, slot_name)
                req_id += 1

        resp = await client.post(rpc_url, json_body=batch_req)
        if resp.status_code != 200:
            continue
        results = resp.json()
        if not isinstance(results, list):
            continue

        per_target_slots: dict[str, dict[str, str]] = {t.target_key: {} for t in chunk}
        for item in results:
            if not isinstance(item, dict) or "id" not in item:
                continue
            pair = id_lookup.get(int(item["id"]))
            if not pair:
                continue
            target, slot_name = pair
            if addr := parse_slot_address(item.get("result")):
                per_target_slots[target.target_key][slot_name] = addr

        for target in chunk:
            slots = per_target_slots.get(target.target_key, {})
            new_state = {"slots": slots}
            updated_states[target.target_key] = new_state

            prev = stored_states.get(target.target_key)
            if seed_only or prev is None:
                continue

            old_slots = prev.get("slots") or {}
            programs = slug_map.get(target.target_key, [])
            if not programs:
                continue
            primary_slug, primary_project, primary_url = programs[0]

            for slot_name, new_impl in slots.items():
                old_impl = old_slots.get(slot_name)
                if old_impl and old_impl != new_impl:
                    events.append(
                        ChangeEvent(
                            dedupe_key=make_dedupe_key(
                                primary_slug,
                                EventType.ONCHAIN_PROXY_UPGRADED,
                                f"{target.target_key}:{slot_name}:{old_impl}->{new_impl}",
                            ),
                            priority=Priority.P0,
                            event_type=EventType.ONCHAIN_PROXY_UPGRADED,
                            slug=primary_slug,
                            project=primary_project,
                            program_url=primary_url,
                            title=(
                                f"[P0] {primary_project} — On-Chain Proxy Upgraded ({chain})"
                            ),
                            summary=(
                                f"In-scope proxy `{target.address}` on `{chain}` upgraded "
                                f"`{slot_name}` implementation from `{old_impl}` to `{new_impl}`."
                            ),
                            details={
                                "chain": chain,
                                "proxy": target.address,
                                "slot": slot_name,
                                "old_implementation": old_impl,
                                "new_implementation": new_impl,
                                "affected_programs": [s for s, _, _ in programs],
                            },
                            links=[
                                ("Proxy", f"{target.explorer_base}/address/{target.address}"),
                                ("New Impl", f"{target.explorer_base}/address/{new_impl}"),
                                ("Scope", primary_url),
                            ],
                        )
                    )

    return updated_states, events
