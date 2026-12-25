from __future__ import annotations

import asyncio
import random
from urllib.parse import urlparse

import httpx

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class UpstreamBlockedError(RuntimeError):
    """Raised when an upstream host returns a WAF/bot challenge (403/cf-mitigated)."""


class SentinelHttpClient:
    """Shared async HTTP/2 client with per-host concurrency limits and retry backoff."""

    def __init__(
        self,
        *,
        immunefi_concurrency: int = 3,
        github_concurrency: int = 4,
        rpc_concurrency: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            http2=True,
            follow_redirects=True,
            timeout=httpx.Timeout(20.0, connect=10.0),
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept-Encoding": "gzip"},
            transport=transport,
        )
        self._semaphores: dict[str, asyncio.Semaphore] = {
            "immunefi.com": asyncio.Semaphore(immunefi_concurrency),
            "api.github.com": asyncio.Semaphore(github_concurrency),
            "rpc": asyncio.Semaphore(rpc_concurrency),
        }

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> SentinelHttpClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    def _get_semaphore(self, url: str) -> asyncio.Semaphore:
        host = (urlparse(url).hostname or "").lower()
        if "immunefi.com" in host:
            return self._semaphores["immunefi.com"]
        if "github.com" in host:
            return self._semaphores["api.github.com"]
        return self._semaphores["rpc"]

    @staticmethod
    def _is_cloudflare_challenge(resp: httpx.Response) -> bool:
        if resp.headers.get("cf-mitigated"):
            return True
        if resp.status_code == 403:
            ctype = resp.headers.get("content-type", "").lower()
            if "text/html" in ctype:
                body_lower = resp.text[:2048].lower()
                if "just a moment" in body_lower or "cf-browser-verification" in body_lower:
                    return True
        return False

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: object | None = None,
        params: dict[str, str | int] | None = None,
        max_retries: int = 3,
    ) -> httpx.Response:
        sem = self._get_semaphore(url)
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            try:
                async with sem:
                    resp = await self._client.request(
                        method,
                        url,
                        headers=headers,
                        json=json_body,
                        params=params,
                    )
                if self._is_cloudflare_challenge(resp):
                    raise UpstreamBlockedError(
                        f"Blocked by upstream challenge on {url} (status={resp.status_code})"
                    )
                if resp.status_code in {429, 502, 503, 504} and attempt < max_retries:
                    retry_after = resp.headers.get("retry-after")
                    if retry_after and retry_after.isdigit():
                        delay = min(float(retry_after), 60.0)
                    else:
                        delay = min(2.0 ** (attempt + 1) + random.uniform(0.1, 0.8), 30.0)
                    await asyncio.sleep(delay)
                    continue
                return resp
            except UpstreamBlockedError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt >= max_retries:
                    break
                delay = min(1.5 * (2**attempt) + random.uniform(0.1, 0.5), 15.0)
                await asyncio.sleep(delay)

        assert last_exc is not None
        raise last_exc

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str | int] | None = None,
        max_retries: int = 3,
    ) -> httpx.Response:
        return await self.request(
            "GET", url, headers=headers, params=params, max_retries=max_retries
        )

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: object | None = None,
        max_retries: int = 2,
    ) -> httpx.Response:
        return await self.request(
            "POST", url, headers=headers, json_body=json_body, max_retries=max_retries
        )
