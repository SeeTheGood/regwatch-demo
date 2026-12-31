"""Anonymous demo sessions for one ASGI worker. No browser-supplied file paths."""

from __future__ import annotations

import asyncio
import secrets
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from fastapi import FastAPI, HTTPException, Request
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING:
    from .server import Workspace


IDLE_SECONDS = 30 * 60
MAX_SESSIONS = 32
MAX_BODY = 16 * 1024
MAX_STREAMS = 3


@dataclass
class Visitor:
    workspace: Workspace
    expires: float
    requests: int = 0
    streams: int = 0

    def expired(self) -> bool:
        return time.monotonic() >= self.expires


class DemoSessions:
    """Only the event loop accesses the registry; the workspace locks its own graph."""

    def __init__(self, factory: Callable[[], Workspace]):
        self.factory = factory
        self.visitors: dict[str, Visitor] = {}

    def reap(self) -> None:
        for key, visitor in list(self.visitors.items()):
            if visitor.expired() and not visitor.requests and visitor.workspace.status != "running":
                del self.visitors[key]
                visitor.workspace.close()

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(30)
            self.reap()

    @asynccontextmanager
    async def lifespan(self, app: FastAPI):
        task = asyncio.create_task(self._sweep())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            for visitor in self.visitors.values():
                await asyncio.to_thread(visitor.workspace.close)
            self.visitors.clear()


class DemoMiddleware:
    """Bind before dispatch, including the first page load and the entire SSE response."""

    def __init__(self, app: ASGIApp, sessions: DemoSessions):
        self.app = app
        self.sessions = sessions

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request = Request(scope)
        path = scope["path"].rstrip("/") or "/"
        if path not in ("/", "/static/index.html", "/api/state", "/api/health",
                        "/api/stream", "/api/run", "/api/decision", "/api/task/assign"):
            return await self.app(scope, receive, send)

        async def refuse(status: int, detail: str) -> None:
            response = JSONResponse({"detail": detail}, status, headers={"Cache-Control": "no-store"})
            await response(scope, receive, send)

        # Render terminates TLS before forwarding to Uvicorn. Never downgrade a
        # public cookie even if proxy headers have not been enabled in Uvicorn.
        secure = (request.url.scheme == "https"
                  or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"
                  or request.url.hostname not in ("localhost", "127.0.0.1", "::1", "testserver"))
        cookie = "__Host-regwatch_demo" if secure else "regwatch_demo"
        if request.method == "POST":
            origin = request.headers.get("origin")
            expected = ("https://" if secure else "http://") + request.headers.get("host", "")
            if ((origin and origin != expected)
                    or request.headers.get("sec-fetch-site") not in (None, "none", "same-origin")):
                return await refuse(403, "Use the demo page to submit changes.")

        self.sessions.reap()
        key = request.cookies.get(cookie, "")
        visitor = self.sessions.visitors.get(key)
        if visitor and visitor.expired():
            visitor = None
        stream = path == "/api/stream"
        new = visitor is None
        # A load balancer has no session. Its probes must not consume slots.
        if not visitor and path != "/api/health":
            if path in ("/api/decision", "/api/task/assign"):
                return await refuse(409, "Demo session expired. Reload the page and start a new scan.")
            if len(self.sessions.visitors) >= MAX_SESSIONS:
                return await refuse(503, "The demo is busy. Please try again later.")
            key = secrets.token_urlsafe(32)
            visitor = Visitor(self.sessions.factory(), time.monotonic() + IDLE_SECONDS)
            self.sessions.visitors[key] = visitor
        if visitor and (visitor.requests >= 8 or (stream and visitor.streams >= MAX_STREAMS)):
            return await refuse(429, "Too many open demo requests. Close extra tabs and retry.")

        request.state.visitor = visitor
        cookie_response = Response()
        if visitor and (new or not stream):
            visitor.expires = time.monotonic() + IDLE_SECONDS
            cookie_response.set_cookie(cookie, key, max_age=IDLE_SECONDS, secure=secure,
                                       httponly=True, samesite="lax", path="/")

        async def private_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "set-cookie" in cookie_response.headers:
                    headers.append("Set-Cookie", cookie_response.headers["set-cookie"])
                headers["Cache-Control"] = "private, no-store"
                headers.add_vary_header("Cookie")
                headers["Referrer-Policy"] = "no-referrer"
            if stream:
                await asyncio.wait_for(send(message), timeout=15)
            else:
                await send(message)

        remaining = MAX_BODY
        body_deadline = time.monotonic() + 15

        async def limited_receive() -> Message:
            nonlocal remaining
            try:
                message = await asyncio.wait_for(receive(), body_deadline - time.monotonic())
            except asyncio.TimeoutError:
                raise HTTPException(408, "Demo request timed out.") from None
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, "Demo request is too large.")
            return message

        if not visitor:
            return await self.app(scope, receive, private_send)
        visitor.requests += 1
        visitor.streams += int(stream)
        try:
            await self.app(scope, limited_receive if request.method == "POST" else receive, private_send)
        finally:
            visitor.requests -= 1
            visitor.streams -= int(stream)
            if visitor.expired():
                self.sessions.reap()
