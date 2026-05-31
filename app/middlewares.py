"""FastAPI middleware for caching, rate-limiting, and request tracing."""

from __future__ import annotations

import time
import uuid

from fastapi import FastAPI, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Inject a unique ``X-Request-ID`` header on every response.

    If the client sends one via ``X-Request-ID`` it is echoed back.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: callable) -> Response:  # type: ignore[type-arg]
        req_id = request.headers.get("X-Request-ID", uuid.uuid4().hex[:16])
        response: Response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response


class ResponseTimeMiddleware(BaseHTTPMiddleware):
    """Log the wall-clock duration of each request in ``X-Response-Time``."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: callable) -> Response:  # type: ignore[type-arg]
        start = time.monotonic()
        response: Response = await call_next(request)
        elapsed = (time.monotonic() - start) * 1000
        response.headers["X-Response-Time"] = f"{elapsed:.1f}ms"
        return response


def register_middlewares(app: FastAPI) -> None:
    """Register all middlewares on the FastAPI application.

    Middleware order: first registered = outermost (executes first on
    request, last on response).
    """
    app.add_middleware(ResponseTimeMiddleware)  # type: ignore[arg-type]
    app.add_middleware(RequestIDMiddleware)  # type: ignore[arg-type]