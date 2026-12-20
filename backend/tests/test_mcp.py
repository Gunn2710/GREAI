"""The read-only MCP server: who gets in, and that its tools only read."""
import time

import jwt
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from starlette.testclient import TestClient

from app import auth, mcp_server
from app.config import Settings, get_settings
from app.db import Base, SessionLocal
from app.models import Account
from app.services import accounts
from tests.test_auth import CLERK_KEY, ISSUER, OTHER_KEY, SAFE, clerk_mode, me, token  # noqa: F401

URL = "https://gre.example.test/api/mcp"
HEADERS = {"Accept": "application/json, text/event-stream"}


def agent_token(typ="at+jwt", key=None, **overrides) -> str:
    """Like test_auth's session token, but the kind Clerk gives an OAuth client."""
    now = int(time.time())
    claims = {"sub": "user_owner", "iss": ISSUER, "iat": now, "exp": now + 86400, "aud": [URL], "client_id": "agent"}
    claims = {k: v for k, v in (claims | overrides).items() if v is not None}
    return jwt.encode(claims, key or CLERK_KEY, algorithm="RS256", headers={"kid": "clerk-key-1", "typ": typ})


@pytest.fixture
def clerk(clerk_mode, monkeypatch):  # noqa: F811
    """Clerk sign-in with one approved account; counts the calls for user info."""
    settings = get_settings()
    monkeypatch.setattr(settings, "mcp_url", URL)
    monkeypatch.setattr(settings, "allowed_emails", ["owner@example.com"])
    with SessionLocal() as db:  # they've used the website before
        accounts.sign_in(db, "user_owner")
        accounts.sign_in(db, "user_second")
    state = {"info": {"sub": "user_owner", "email": "owner@example.com", "email_verified": True}, "calls": 0}

    def userinfo(_token):
        state["calls"] += 1
        if isinstance(state["info"], Exception):
            raise state["info"]
        return state["info"]

    monkeypatch.setattr(auth, "_fetch_userinfo", userinfo)
    auth._agents.clear()
    yield state
    auth._agents.clear()


@pytest.fixture
def agent(client, clerk):
    with TestClient(mcp_server.build_app(), base_url="https://gre.example.test") as c:
        yield c


def call(agent, method, bearer=None, **params):
    headers = HEADERS | ({"Authorization": f"Bearer {bearer}"} if bearer else {})
    return agent.post("/api/mcp", headers=headers,
                      json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def use(agent, name, bearer=None, **arguments) -> str:
    result = call(agent, "tools/call", bearer or agent_token(), name=name, arguments=arguments).json()["result"]
    assert not result.get("isError"), result
    return result["content"][0]["text"]


def test_agent_without_a_token_is_sent_to_clerk(agent):
    res = call(agent, "tools/list")
    assert res.status_code == 401
    metadata_url = "https://gre.example.test/.well-known/oauth-protected-resource/api/mcp"
    assert f'resource_metadata="{metadata_url}"' in res.headers["www-authenticate"]
    metadata = agent.get(metadata_url).json()
    assert metadata["resource"] == URL
    assert metadata["authorization_servers"] == [ISSUER]
    assert metadata["scopes_supported"] == ["openid", "email"]


def test_approved_agent_gets_only_read_tools(agent):
    tools = call(agent, "tools/list", agent_token()).json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "progress", "vocab_sets", "weak_spots", "recent_activity",
        "look_up_word", "find_words_by_meaning", "word_history",
    }
    assert all(t["annotations"]["readOnlyHint"] and t["description"] for t in tools)


@pytest.mark.parametrize("bad", [
    dict(exp=int(time.time()) - 120),
    dict(iss="https://evil.example.test"),
    dict(aud=["https://other.example.test/api/mcp"]),  # issued for another server
    dict(aud=None),
    dict(sub=None),
    dict(key=OTHER_KEY),                               # forged signature
    dict(typ="JWT"),                                   # not an agent's token
])
def test_bad_agent_tokens_are_refused(agent, clerk, bad):
    assert call(agent, "tools/list", agent_token(**bad)).status_code == 401
    assert clerk["calls"] == 0


@pytest.mark.parametrize("info", [
    {"sub": "user_owner", "email": "stranger@example.com", "email_verified": True},
    {"sub": "user_owner", "email": "owner@example.com", "email_verified": False},
    {"sub": "user_owner"},
    {"sub": "user_else", "email": "owner@example.com", "email_verified": True},
    HTTPException(401, "revoked"),
    HTTPException(503, "Clerk is down"),
])
def test_unapproved_or_unconfirmed_accounts_are_refused(agent, clerk, info):
    clerk["info"] = info
    assert call(agent, "tools/list", agent_token()).status_code == 401


def test_session_and_agent_tokens_are_not_interchangeable(client, agent):
    assert call(agent, "tools/list", token(sub="user_owner", primaryEmail="owner@example.com")).status_code == 401
    # Even one carrying everything the website checks can't reach the API, which can change data.
    for claims in ({}, {"aud": None}):
        assert me(client, agent_token(primaryEmail="owner@example.com", **claims)).status_code == 401


def test_clerk_is_asked_again_only_after_a_while(agent, clerk, monkeypatch):
    bearer = agent_token()
    for _ in range(3):
        assert call(agent, "tools/list", bearer).status_code == 200
    assert clerk["calls"] == 1
    monkeypatch.setattr(auth, "AGENT_RECHECK_SECONDS", 0)
    auth._agents.clear()
    call(agent, "tools/list", bearer)
    clerk["info"] = HTTPException(401, "revoked")
    assert call(agent, "tools/list", bearer).status_code == 401


def test_each_agent_sees_its_own_student(client, agent, clerk):
    assert '"target_verbal": null' in use(agent, "progress")
    client.put("/api/me/profile", json={"target_verbal": 165, "daily_new_words": 5},
               headers={"Authorization": f"Bearer {token(sub='user_owner', primaryEmail='owner@example.com')}"})
    assert '"target_verbal": 165' in use(agent, "progress")
    clerk["info"] = {"sub": "user_second", "email": "owner@example.com", "email_verified": True}
    assert '"target_verbal": null' in use(agent, "progress", agent_token(sub="user_second"))


def test_agent_needs_an_account_from_the_website(agent, clerk, db):
    clerk["info"] = {"sub": "user_never_seen", "email": "owner@example.com", "email_verified": True}
    assert call(agent, "tools/list", agent_token(sub="user_never_seen")).status_code == 401
    assert db.get(Account, "user_never_seen") is None


def test_open_sign_up_lets_anyones_agent_read_their_own_data(agent, clerk, monkeypatch):
    clerk["info"] = {"sub": "user_second", "email": "stranger@example.com", "email_verified": True}
    bearer = agent_token(sub="user_second")
    assert call(agent, "tools/list", bearer).status_code == 401  # by invitation: not on the list
    for signup in ("open", "paused"):
        monkeypatch.setattr(get_settings(), "signup", signup)
        assert call(agent, "tools/list", bearer).status_code == 200
    clerk["info"] = {"sub": "user_agent_only", "email": "x@example.com", "email_verified": True}
    assert call(agent, "tools/list", agent_token(sub="user_agent_only")).status_code == 401  # no account


def test_suspending_someone_stops_their_agent_at_once(agent, db):
    bearer = agent_token()
    assert call(agent, "tools/list", bearer).status_code == 200
    account = db.get(Account, "user_owner")
    try:
        account.status = "suspended"
        db.commit()
        assert call(agent, "tools/list", bearer).status_code == 401
    finally:
        account.status = "active"
        db.commit()
    assert call(agent, "tools/list", bearer).status_code == 200


def test_tools_read_without_changing_anything(agent, db):
    use(agent, "progress")  # a first visit creates the default profile, as opening the app does

    def rows():
        db.rollback()
        return {t.name: db.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = rows()
    assert "laconic" in use(agent, "look_up_word", word="laconic")
    assert use(agent, "find_words_by_meaning", phrase="praise")
    assert '"word": "laconic"' in use(agent, "word_history", word="Laconic")
    for name in ("progress", "vocab_sets", "weak_spots", "recent_activity"):
        assert use(agent, name).startswith("{")
    assert rows() == before


@pytest.mark.parametrize("name", ["mark_known", "review_now", "remember", "forget", "save_sentence", "propose_plan"])
def test_the_coachs_actions_are_not_available(agent, name):
    body = call(agent, "tools/call", agent_token(), name=name, arguments={}).json()
    assert "error" in body or body["result"]["isError"]


def test_get_does_not_hold_a_connection_open(agent):
    res = agent.get("/api/mcp", headers={"Accept": "text/event-stream", "Authorization": f"Bearer {agent_token()}"})
    assert res.status_code == 405


@pytest.mark.parametrize("url", ["http://gre.example.test/api/mcp", "https://gre.example.test", "gre.example.test/api/mcp"])
def test_bad_mcp_addresses_are_refused(url):
    with pytest.raises(ValueError, match="GRE_MCP_URL"):
        Settings(_env_file=None, **SAFE, mcp_url=url)
