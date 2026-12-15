"""A read-only MCP server, so an outside agent (Claude Code, Claude, ...) can look at
a student's progress. On when GRE_MCP_URL is set; served at /api/mcp.

The tools are the study coach's lookups (services/coach/tools.py). The coach's
actions are left out on purpose: in the app each one waits for a click on a
button, and an agent has no such button.

Sign-in is OAuth through Clerk: an agent without a token gets a 401 pointing to
the metadata document, which sends it to Clerk's sign-in page. Tokens are checked
in app/auth.py. In dev mode there is no sign-in and the user is "dev-user".
"""
import json
import logging

import anyio.to_thread
from fastapi import HTTPException
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette

from app.auth import verify_agent_token
from app.config import get_settings
from app.db import SessionLocal
from app.services.coach.prompts import TOOLS
from app.services.coach.tools import Tools, snapshot

log = logging.getLogger("uvicorn.error")

PATH = "/api/mcp"
# Where agents look for the sign-in details (RFC 9728); vercel.json routes it here.
METADATA_PATH = f"/.well-known/oauth-protected-resource{PATH}"
# What agents ask Clerk for: the email is what the approved list is checked against.
SCOPES = ["openid", "email"]

INSTRUCTIONS = """GRE Prep is an adaptive GRE study app. These tools read the signed-in student's own \
progress and the app's word bank; nothing here changes any data. Start with `progress` for the overall \
picture. To study or change the plan, the student uses the app itself."""

DESCRIPTIONS = {t["name"]: t["description"] for t in TOOLS}


class ClerkVerifier:
    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await anyio.to_thread.run_sync(verify_agent_token, token)
        except HTTPException as exc:
            log.warning("MCP: agent refused (%s)", exc.detail)
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or "unknown"),
            # Clerk only returned the email because these were granted.
            scopes=SCOPES,
            expires_at=claims["exp"],
            resource=get_settings().mcp_url,  # the audience was checked with the token
            subject=claims["sub"],
        )


def _user_id() -> str:
    if get_settings().auth_mode == "dev":
        return "dev-user"
    token = get_access_token()
    if token is None or not token.subject:
        raise RuntimeError("MCP request without a signed-in user")
    return token.subject


def _look_up(tool: str, **args: str) -> str:
    with SessionLocal() as db:
        return Tools(db, _user_id())(tool, args)


def progress() -> str:
    """The student's overall progress: test date and targets, words by comfort level, reviews due,
    streak, accuracy, current study set, practice ratings by question type, and placement level."""
    with SessionLocal() as db:
        return json.dumps(snapshot(db, _user_id()))


def vocab_sets() -> str:
    return _look_up("vocab_sets")


def weak_spots() -> str:
    return _look_up("weak_spots")


def recent_activity() -> str:
    return _look_up("recent_activity")


def look_up_word(word: str) -> str:
    return _look_up("look_up_word", word=word)


def find_words_by_meaning(phrase: str) -> str:
    return _look_up("find_words_by_meaning", phrase=phrase)


def word_history(word: str) -> str:
    return _look_up("word_history", word=word)


READ_TOOLS = [progress, vocab_sets, weak_spots, recent_activity, look_up_word, find_words_by_meaning, word_history]


def build_app() -> Starlette:
    """The MCP server as an ASGI app; its lifespan must run inside the main app's."""
    settings = get_settings()
    signed_in = settings.auth_mode == "clerk"
    server = MCPServer(
        "GRE Prep",
        instructions=INSTRUCTIONS,
        log_level="WARNING",  # it sets up logging for the whole app; INFO logs every request twice
        token_verifier=ClerkVerifier() if signed_in else None,
        auth=AuthSettings(
            issuer_url=settings.clerk_issuer,
            resource_server_url=settings.mcp_url,
            required_scopes=SCOPES,
            validate_token_resource=True,
        ) if signed_in else None,
    )
    for tool in READ_TOOLS:
        server.tool(
            description=DESCRIPTIONS.get(tool.__name__),
            annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
            structured_output=False,
        )(tool)
    app = server.streamable_http_app(
        streamable_http_path=PATH,
        # Each request stands alone: on Vercel the next one may reach another instance.
        stateless_http=True,
        json_response=True,
        # The default only accepts localhost, which protects the dev mode without sign-in.
        # With sign-in every request needs a token, and the host varies behind Vercel.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False) if signed_in else None,
    )
    # Only POST. The library answers GET with an empty stream it never closes, which on
    # Vercel would keep a function running per agent; the spec lets a server refuse it.
    for route in app.routes:
        if route.path == PATH:
            route.methods = {"POST"}
    return app
