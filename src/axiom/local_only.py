"""Keep the API to the browser tab that opened it, on this machine.

The server listens on localhost, but any web page open in the same browser can still send
it requests. Two checks stop that:

- **Host**: only local names (localhost, 127.0.0.1, ::1, plus `server.allowed_hosts`) are
  answered. A DNS-rebinding page (its own domain re-pointed to 127.0.0.1) sends its own
  name as Host and is refused, so it can't read responses or post JSON as if same-origin.
- **Origin**: a request that changes something (any method but GET/HEAD/OPTIONS) from a
  browser must come from the app's own page: `Origin` equal to the Host it was sent to,
  and not `Sec-Fetch-Site: cross-site/same-site`. Cross-site "simple" requests (a form
  post, a fetch without a body) are refused before they reach the API: pausing, resuming
  or cancelling a plot, uploads, ...

Requests without these headers (curl, the deploy scripts, tests) pass: they come from
programs on this machine, not from web pages.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def hostname(netloc: str) -> str:
    """The host name of a `host[:port]` value, lowercased; IPv6 without brackets."""
    netloc = netloc.strip().lower()
    if netloc.startswith("["):  # [::1]:8904
        return netloc[1 : netloc.find("]")] if "]" in netloc else netloc
    return netloc.rsplit(":", 1)[0] if netloc.count(":") == 1 else netloc


def local_hosts(server_host: str, extra: Iterable[str] = ()) -> frozenset[str]:
    """The names this server answers to: localhost, the bind address (unless it is a
    wildcard) and any configured extra names."""
    hosts = set(LOCAL_HOSTS) | {hostname(h) for h in extra}
    if server_host not in ("0.0.0.0", "::", ""):
        hosts.add(hostname(server_host))
    return frozenset(hosts)


class LocalOnly:
    """ASGI middleware: refuse foreign Host headers and cross-site changing requests."""

    def __init__(self, app: ASGIApp, hosts: frozenset[str]) -> None:
        self.app = app
        self.hosts = hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        host = headers.get("host", "")
        if hostname(host) not in self.hosts:
            await self._refuse(scope, receive, send, 421, "this server only answers to localhost")
            return
        if scope.get("method", "GET") not in SAFE_METHODS and not self._same_origin(headers):
            await self._refuse(scope, receive, send, 403, "cross-site requests are not allowed")
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _same_origin(headers: dict[str, str]) -> bool:
        if headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return False
        origin = headers.get("origin")
        if origin is None:
            return True  # not sent by a web page (curl, scripts) or an old browser
        parts = urlsplit(origin)
        return origin != "null" and parts.netloc.lower() == headers.get("host", "").lower()

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, status: int, detail: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)
