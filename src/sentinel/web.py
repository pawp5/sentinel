from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable

from sentinel.store.sqlite_wal import SentinelStore


async def start_http_server(
    port: int,
    store: SentinelStore,
    tick_secret: str,
    on_tick: Callable[[], Awaitable[dict[str, object]]],
) -> asyncio.AbstractServer:
    """Minimal stdlib asyncio HTTP server exposing /healthz and authenticated POST /tick."""

    async def handle_client(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.read(4096), timeout=5.0)
            text = raw.decode("utf-8", "ignore")
            lines = text.splitlines()
            if not lines:
                writer.close()
                return
            parts = lines[0].split(" ")
            method = parts[0].upper() if len(parts) > 0 else "GET"
            path = parts[1].split("?", 1)[0] if len(parts) > 1 else "/"

            headers: dict[str, str] = {}
            for ln in lines[1:]:
                if not ln:
                    break
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            status = "200 OK"
            if path == "/healthz":
                body_obj = {"status": "ok", "stats": store.get_stats()}
            elif path == "/tick" and method == "POST":
                auth = headers.get("authorization", "")
                expected = f"Bearer {tick_secret}" if tick_secret else ""
                if tick_secret and auth != expected:
                    status = "401 Unauthorized"
                    body_obj = {"error": "unauthorized"}
                else:
                    result = await on_tick()
                    body_obj = {"status": "ok", "tick": result}
            else:
                status = "404 Not Found"
                body_obj = {"error": "not_found"}

            body_bytes = json.dumps(body_obj).encode("utf-8")
            resp_head = (
                f"HTTP/1.1 {status}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body_bytes)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(resp_head + body_bytes)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    return await asyncio.start_server(handle_client, host="0.0.0.0", port=port)
