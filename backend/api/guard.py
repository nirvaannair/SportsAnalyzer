"""Who may use the local API (code review 2026-12-06, S1, S2, S5).

Only the dashboard (through Vite, so same-origin) and the Stake helper may drive the API:

- A request must name this computer as its host (app.allowed_hosts): a page whose domain was re-pointed to
  127.0.0.1 (DNS rebinding) sends its own domain as the host and is refused (S1).
- A request the browser marks as cross-site (`Sec-Fetch-Site: cross-site`) is refused, GETs included, so no
  other website can trigger an expensive or writing request with an <img> tag (S5).
- Writes need the dashboard's custom header, which a foreign page can't add without a CORS preflight we deny.
- The helper's routes need this install's helper secret. The app writes it once into the extension folder
  (extension/helper_secret.json, git-ignored); the extension reads it from its own folder, which web pages can't.
  No pairing step, and nothing to copy by hand. A helper without it (one older than v0.1.11) gets only the
  self-update answer from its heartbeat, so it can still load the new version by itself.
"""

from __future__ import annotations

import hmac
import json
import secrets
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg

HELPER_PREFIXES = ("/api/stake/helper/", "/api/logs/helper")
HEARTBEAT = "/api/stake/helper/heartbeat"
SECRET_HEADER = "x-helper-secret"


def secret_file() -> Path:
    return PROJECT_ROOT / "extension" / "helper_secret.json"


def helper_secret() -> str:
    """This install's helper secret, made the first time it is needed."""
    path = secret_file()
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("secret")
        if isinstance(value, str) and value:
            return value
    except (OSError, ValueError):
        pass
    value = secrets.token_urlsafe(32)
    path.write_text(json.dumps({"secret": value}), encoding="utf-8")
    return value


def is_helper(request: Request) -> bool:
    """The request carries this install's helper secret."""
    given = request.headers.get(SECRET_HEADER, "")
    return bool(given) and hmac.compare_digest(given, helper_secret())


def _refuse(detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=403)


async def guard(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)
    host = (request.url.hostname or "").lower()
    if host not in {h.lower() for h in cfg("app.allowed_hosts")}:
        return _refuse(f"Host {host!r} is not this computer")
    helper_route = path.startswith(HELPER_PREFIXES)
    helper = helper_route and is_helper(request)
    request.state.helper = helper
    if helper_route and not helper and path != HEARTBEAT:
        return _refuse("Missing or wrong helper secret: reload the Stake helper extension")
    if request.headers.get("sec-fetch-site") == "cross-site" and not helper and path != HEARTBEAT:
        return _refuse("Cross-site request refused")
    writes = request.method not in ("GET", "HEAD", "OPTIONS")
    if writes and request.headers.get("x-requested-by") != "sportsanalyzer":
        return _refuse("Missing X-Requested-By header")
    return await call_next(request)
