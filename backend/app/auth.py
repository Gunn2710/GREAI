"""Request authentication.

Dev mode trusts an `X-Dev-User` header so the app works before Clerk is wired
up. Clerk mode verifies the session JWT the Clerk frontend SDK sends as
`Authorization: Bearer <token>` and uses its `sub` claim (the Clerk user id,
e.g. "user_2abc...") as the user id.

Outside agents sign in through Clerk too, but get a different kind of token (an
OAuth access token). Those work only on the read-only MCP server
(app/mcp_server.py), never on this API, and session tokens don't work there.
"""
import hashlib
import json
import time
import urllib.error
import urllib.request
from functools import lru_cache

import jwt
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.models import Account
from app.services import accounts

CLOCK_SKEW_SECONDS = 5  # Clerk session tokens live 60 s; tolerate small clock drift


@lru_cache
def _jwks_client(url: str) -> jwt.PyJWKClient:
    # Caches Clerk's signing keys; refetches when a token names an unknown key id.
    return jwt.PyJWKClient(url, cache_keys=True)


def _is_agent_token(token: str) -> bool:
    """Clerk signs both kinds of token with the same keys; the header's `typ` tells them apart."""
    typ = str(jwt.get_unverified_header(token).get("typ") or "").lower()
    return typ.removeprefix("application/") == "at+jwt"


def _claims(token: str, *, agent: bool) -> dict:
    """The verified claims of a Clerk session token, or of an agent's access token."""
    settings = get_settings()
    if not settings.clerk_jwks_url or not settings.clerk_issuer:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Clerk is not configured")
    try:
        if _is_agent_token(token) != agent:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong kind of token")
        key = _jwks_client(settings.clerk_jwks_url).get_signing_key_from_jwt(token)
    except jwt.PyJWKClientConnectionError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Could not reach Clerk to verify the session") from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid session token") from exc
    try:
        return jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            issuer=settings.clerk_issuer,
            # An agent's token names the server it was issued for.
            audience=settings.mcp_url if agent else None,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "sub", "iss"] + (["aud"] if agent else [])},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid session token") from exc


def _verify_clerk_token(token: str) -> dict:
    settings = get_settings()
    claims = _claims(token, agent=False)

    # Clerk recommends checking the authorized party so a token minted for
    # another site can't be replayed here.
    azp = claims.get("azp")
    if settings.clerk_authorized_parties and azp and azp not in settings.clerk_authorized_parties:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session token is for a different site")

    _require_approved(claims.get("primaryEmail"))
    return claims


NOT_APPROVED = "account_not_approved"


def _require_approved(email: object) -> None:
    """Authorization: a valid Clerk session only proves who the user is. While sign-up is
    by invitation (GRE_SIGNUP) and GRE_ALLOWED_EMAILS is set, that email must also be on
    the list. Otherwise the email doesn't matter: see sign_in in services/accounts.py.

    The email comes from the `primaryEmail` claim, which the Clerk session
    token is customized to include (Clerk dashboard -> Sessions). Clerk's own
    sign-up restrictions don't stop accounts that already exist; this does.
    """
    settings = get_settings()
    allowed = {e.strip().lower() for e in settings.allowed_emails if e.strip()}
    if settings.signup != "invite" or not allowed:
        return
    if str(email or "").strip().lower() not in allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_APPROVED)


# Agents last checked with Clerk: a hash of the token -> (when to ask again, user info).
_agents: dict[str, tuple[float, dict]] = {}
AGENT_RECHECK_SECONDS = 300


def _fetch_userinfo(token: str) -> dict:
    """Who an access token belongs to, from Clerk. Refused once access is revoked."""
    request = urllib.request.Request(
        f"{get_settings().clerk_issuer}/oauth/userinfo",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "mcp-server"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Access was revoked or has expired") from exc
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Could not reach Clerk to verify the agent") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Could not reach Clerk to verify the agent") from exc


def verify_agent_token(token: str) -> dict:
    """Claims of an OAuth access token issued to an agent for the MCP server.

    Access tokens last a day and don't carry the email, so Clerk is asked for it
    (at most every few minutes per token). That applies the approved list, and
    cuts an agent off soon after its access is revoked in Clerk. The account is
    checked every time, so suspending someone also stops their agents at once.
    """
    claims = _claims(token, agent=True)
    key, now = hashlib.sha256(token.encode()).hexdigest(), time.monotonic()
    recheck_at, info = _agents.get(key, (0.0, {}))
    if now >= recheck_at:
        info = _fetch_userinfo(token)
        for old in [k for k, (until, _) in _agents.items() if until <= now]:
            del _agents[old]
        _agents[key] = (now + AGENT_RECHECK_SECONDS, info)
    if info.get("sub") != claims["sub"]:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid access token")
    _require_approved(info.get("email") if info.get("email_verified") is not False else None)
    with SessionLocal() as db:
        accounts.require_known(db, claims["sub"])
    return claims


def current_account(
    authorization: str | None = Header(default=None),
    x_dev_user: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Account:
    """The signed-in person's account. Refused if it's suspended."""
    settings = get_settings()
    if settings.auth_mode == "dev":
        return accounts.sign_in(db, (x_dev_user or accounts.DEV_ADMIN)[:64])

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    claims = _verify_clerk_token(authorization.split(" ", 1)[1])
    return accounts.sign_in(db, claims["sub"], claims.get("primaryEmail"))


def current_user_id(account: Account = Depends(current_account)) -> str:
    return account.user_id


def require_admin(account: Account = Depends(current_account)) -> Account:
    """For admin routes: put it on the whole router (tests check every /api/admin route has it)."""
    if not accounts.is_admin(account):
        raise HTTPException(status.HTTP_403_FORBIDDEN, accounts.ADMIN_ONLY)
    return account
