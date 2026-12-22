"""Host and Origin checks, plus response headers."""

import logging
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

TRACE = 5
logging.addLevelName(TRACE, "TRACE")
logging.TRACE = TRACE


def _trace(self, msg, *args, **kwargs):
    if self.isEnabledFor(TRACE):
        self._log(TRACE, msg, args, **kwargs)


logging.Logger.trace = _trace

log = logging.getLogger(__name__)

_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class GuardMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        from ezui.web import reconnect
        from ezui.web.reconnect import PROTOCOL_PATHS

        host_header = request.headers.get("host", "")
        origin = request.headers.get("origin", "")
        protocol = request.url.path in PROTOCOL_PATHS
        cors = protocol and reconnect.allowed_origin(origin)
        if protocol and request.method == "OPTIONS":
            if not cors or request.headers.get("access-control-request-method") != "POST":
                return Response(status_code=403)
            if request.headers.get("access-control-request-headers", "").lower() != "content-type":
                return Response(status_code=403)
            return Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "POST",
                    "Access-Control-Allow-Headers": "Content-Type",
                    "Cache-Control": "no-store",
                    "Vary": "Origin",
                },
            )
        if request.method == "POST":
            origin = request.headers.get("origin") or request.headers.get("referer")
            if origin:
                parsed = urlparse(origin)
                origin_host = parsed.netloc.lower()
                if origin_host != host_header.lower() and not cors:
                    return HTMLResponse("bad origin", status_code=403)
        response = await call_next(request)
        for key, value in _HEADERS.items():
            if key == "Content-Security-Policy" and request.url.path.startswith(
                "/network/reconnect/"
            ):
                response.headers.setdefault(key, value)
            elif key == "Referrer-Policy" and request.url.path.startswith("/network/reconnect/"):
                response.headers[key] = "no-referrer"
            else:
                response.headers[key] = value
        if cors:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        log.trace("%s %s -> %s", request.method, request.url.path, response.status_code)
        return response
