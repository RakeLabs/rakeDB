"""Web authentication. Required before exposing beyond localhost."""

from __future__ import annotations

import hmac
import os
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from ..config import WebConfig

_basic = HTTPBasic(auto_error=False)


def _is_localhost(request: Request) -> bool:
    """True only for an explicit loopback client address.

    An empty/missing client host (some proxies, ASGI servers, tests) is *not*
    trusted as localhost: doing so would silently disable authentication.
    """
    host = request.client.host if request.client else ""
    return host in {"127.0.0.1", "::1", "localhost"}


def make_auth_dependency(cfg: WebConfig):
    async def authenticate(
        request: Request,
        basic: Annotated[HTTPBasicCredentials | None, Depends(_basic)] = None,
    ) -> str:
        # Localhost without auth is a development convenience only; it must never
        # weaken explicitly enabled authentication.
        bypass_localhost = cfg.allow_localhost_no_auth and not cfg.auth_enabled
        if not cfg.auth_enabled:
            if bypass_localhost and _is_localhost(request):
                return "localhost"
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
        token = os.environ.get(cfg.auth_token_env, "")
        password = os.environ.get(cfg.basic_password_env, "")
        # Bearer token
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer ") and token:
            provided = auth_header[7:].strip()
            if hmac.compare_digest(provided, token):
                return "token"
        # HTTP Basic
        if basic is not None and password:
            ok_user = hmac.compare_digest(basic.username, cfg.basic_username)
            ok_pass = hmac.compare_digest(basic.password, password)
            if ok_user and ok_pass:
                return basic.username
        # localhost bypass when allowed (never when auth is enabled)
        if bypass_localhost and _is_localhost(request):
            return "localhost"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )

    return authenticate
