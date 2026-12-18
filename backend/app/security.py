"""Local-only request guards.

Binding to 127.0.0.1 keeps other machines out, but a web page in the user's own browser can
still try to reach a loopback service. These guards close the common paths:

* Host header must be a loopback name (blocks DNS-rebinding attacks).
* State-changing requests and WebSocket upgrades must come from the app's own origin (or
  the local Vite dev server); cross-site requests are rejected.
* POST bodies must be JSON, which browsers cannot send cross-origin without a preflight.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def host_allowed(host_header: str | None, extra_hosts: set[str] | None = None) -> bool:
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):
        name = host.split("]", 1)[0] + "]"
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return name in LOOPBACK_HOSTS or name in (extra_hosts or set())


def origin_allowed(origin: str | None, allowed: set[str]) -> bool:
    """Requests without an Origin header (curl, same-origin GETs) are allowed."""
    if origin is None:
        return True
    return origin.strip().lower().rstrip("/") in allowed


class LocalOnlyMiddleware:
    def __init__(self, app: ASGIApp, allowed_origins: set[str], extra_hosts: set[str] | None = None):
        self.app = app
        self.allowed_origins = {o.lower() for o in allowed_origins}
        self.extra_hosts = extra_hosts or set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if not host_allowed(headers.get("host"), self.extra_hosts):
            await self._reject(
                scope, send, 421, "invalid_host", "Requests must use a loopback host name such as 127.0.0.1."
            )
            return
        origin = headers.get("origin")
        if scope["type"] == "websocket":
            if not origin_allowed(origin, self.allowed_origins):
                await self._reject(
                    scope, send, 403, "forbidden_origin", "Cross-site WebSocket connections are not allowed."
                )
                return
        elif scope.get("method", "GET").upper() in UNSAFE_METHODS:
            if not origin_allowed(origin, self.allowed_origins) or headers.get("sec-fetch-site") == "cross-site":
                await self._reject(scope, send, 403, "forbidden_origin", "Cross-site requests are not allowed.")
                return
            content_type = headers.get("content-type", "")
            content_length = headers.get("content-length", "0")
            has_body = content_length not in ("", "0") or "transfer-encoding" in headers
            if has_body and not content_type.lower().startswith("application/json"):
                await self._reject(
                    scope, send, 415, "unsupported_media_type", "Request bodies must be application/json."
                )
                return
        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, send: Send, status: int, code: str, message: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"error": {"code": code, "message": message, "field": None}}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})
