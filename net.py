"""Small async HTTP helper with bounded retries (owner: Pratham).

Retries at most twice (backoff 1 s, then 3 s), and only for timeouts, connection errors, 429 and 5xx.
A raw socket/TLS error (OSError, e.g. ssl.SSLError) is retried too, and after the last try it is raised as
`httpx.TransportError`, so callers only need `except httpx.HTTPError`. Every call has a timeout. Tests swap `TRANSPORT` for an `httpx.MockTransport` and zero `BACKOFF`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import httpx

log = logging.getLogger("coldproof.net")

TRANSPORT: Optional[httpx.AsyncBaseTransport] = None
BACKOFF: tuple[float, ...] = (1.0, 3.0)
USER_AGENT = "ColdProof/1.0 (+https://github.com/pgala3183/fetchathon)"


def timeout(read: float = 20.0, connect: float = 5.0) -> httpx.Timeout:
    return httpx.Timeout(read, connect=connect)


def client(read_timeout: float = 20.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout(read_timeout), transport=TRANSPORT, follow_redirects=True,
                             headers={"User-Agent": USER_AGENT})


def _retryable(status: int) -> bool:
    return status == 429 or status >= 500


async def request(c: httpx.AsyncClient, method: str, url: str, *, retries: int = 2, **kwargs: Any) -> httpx.Response:
    """Send a request; returns the final response (any status) or raises the final transport error."""
    attempts = min(retries, len(BACKOFF)) + 1
    for attempt in range(attempts):
        last = attempt == attempts - 1
        try:
            response = await c.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError, OSError) as exc:   # OSError covers raw ssl.SSLError / resets
            if last:
                if isinstance(exc, httpx.HTTPError):
                    raise
                # Surface a raw socket/TLS error as httpx's own transport error, so every caller's
                # `except httpx.HTTPError` maps it to its "couldn't reach" message instead of crashing.
                raise httpx.TransportError(f"{type(exc).__name__}: {exc}", request=httpx.Request(method, url)) from exc
            log.warning("http retry", extra={"url": url.split("?")[0], "error": type(exc).__name__})
        else:
            if last or not _retryable(response.status_code):
                return response
            log.warning("http retry", extra={"url": url.split("?")[0], "status": response.status_code})
        await asyncio.sleep(BACKOFF[attempt])
    raise AssertionError("unreachable")
