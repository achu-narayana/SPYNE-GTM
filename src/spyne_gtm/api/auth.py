"""Password sign-in for a deployed platform.

When ``GTM_APP_PASSWORD`` is set, every ``/api`` call except sign-in needs a session cookie.
The cookie is an expiry time signed with HMAC-SHA256 under a key derived from the password
and a per-process secret (or ``GTM_SESSION_SECRET``), so changing the password or
restarting signs everyone out. Failed attempts are limited per client address.
Without a password the platform is meant for this machine only (see ``gtm serve``).
"""

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

COOKIE = "gtm_session"
SESSION_SECONDS = 12 * 3600
OPEN_PATHS = {"/api/login", "/api/logout", "/api/session"}
MAX_FAILURES = 8
FAILURE_WINDOW = 600.0


class Auth:
    def __init__(self, password: str | None, session_secret: str | None = None) -> None:
        self.password = password or None
        salt = (session_secret or secrets.token_hex(32)).encode()
        self._key = hashlib.sha256(salt + b"\0" + (password or "").encode()).digest()
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    @property
    def required(self) -> bool:
        return self.password is not None

    def token(self, now: float | None = None) -> str:
        expires = str(int((now or time.time()) + SESSION_SECONDS))
        signature = hmac.new(self._key, expires.encode(), hashlib.sha256).hexdigest()
        return f"{expires}.{signature}"

    def valid(self, token: str | None, now: float | None = None) -> bool:
        if not token or "." not in token:
            return False
        expires, signature = token.split(".", 1)
        expected = hmac.new(self._key, expires.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return False
        return expires.isdigit() and int(expires) > (now or time.time())

    def check_password(self, client: str, attempt: str, now: float | None = None) -> bool:
        moment = now or time.time()
        failures = self._failures[client]
        while failures and failures[0] < moment - FAILURE_WINDOW:
            failures.popleft()
        if len(failures) >= MAX_FAILURES:
            raise HTTPException(429, "too many attempts; wait ten minutes")
        if self.password is not None and hmac.compare_digest(
            attempt.encode(), self.password.encode()
        ):
            failures.clear()
            return True
        failures.append(moment)
        return False


class LoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=200)


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def install_auth(app: FastAPI, auth: Auth) -> None:
    class RequireSession(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
            path = request.url.path
            protected = auth.required and path.startswith("/api/") and path not in OPEN_PATHS
            if protected and not auth.valid(request.cookies.get(COOKIE)):
                return JSONResponse({"detail": "sign in required"}, status_code=401)
            return await call_next(request)

    app.add_middleware(RequireSession)

    @app.get("/api/session")
    async def session(request: Request) -> dict[str, bool]:
        return {
            "required": auth.required,
            "signed_in": not auth.required or auth.valid(request.cookies.get(COOKIE)),
        }

    @app.post("/api/login")
    async def login(body: LoginBody, request: Request, response: Response) -> dict[str, bool]:
        if not auth.required:
            return {"signed_in": True}
        client = request.client.host if request.client else "unknown"
        if not auth.check_password(client, body.password):
            raise HTTPException(401, "wrong password")
        response.set_cookie(
            COOKIE,
            auth.token(),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=_secure(request),
            path="/",
        )
        return {"signed_in": True}

    @app.post("/api/logout")
    async def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(COOKIE, path="/")
        return {"signed_in": False}
