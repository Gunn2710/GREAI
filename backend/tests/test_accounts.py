"""Accounts: who is let in, who is an admin, and that no route is left open."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth
from app.config import Settings, get_settings
from app.main import app
from app.models import Account, utcnow
from app.services import accounts
from tests.test_auth import clerk_mode, me, token  # noqa: F401

# The only routes that work without signing in. Think twice before adding one.
PUBLIC = {"/health", "/api/health", "/api/config"}


def depends_on(dependant, call) -> bool:
    return any(d.call is call or depends_on(d, call) for d in dependant.dependencies)


def api_routes(routes):
    """Every API route, including those of routers kept nested."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif nested := getattr(getattr(route, "original_router", None), "routes", None):
            yield from api_routes(nested)


def test_every_route_needs_sign_in_and_admin_routes_need_an_admin():
    routes = list(api_routes(app.routes))
    assert len(routes) > 25
    for route in routes:
        signed_in = depends_on(route.dependant, auth.current_account)
        assert signed_in != (route.path in PUBLIC), f"{route.methods} {route.path}"
        if route.path.startswith("/api/admin"):
            assert depends_on(route.dependant, auth.require_admin), f"{route.methods} {route.path}"


def change(db, user_id, **values):
    db.rollback()
    account = db.get(Account, user_id, populate_existing=True)
    for key, value in values.items():
        setattr(account, key, value)
    db.commit()


def test_first_sign_in_creates_an_account(client, clerk_mode, db):  # noqa: F811
    res = me(client, token(sub="user_new", primaryEmail="new@example.com"))
    assert res.json() == {"user_id": "user_new", "role": "student", "tier": "complimentary"}
    account = db.get(Account, "user_new")
    assert account.email == "new@example.com" and account.last_seen_at
    me(client, token(sub="user_new", primaryEmail="changed@example.com"))
    db.refresh(account)
    assert account.email == "changed@example.com"


def test_first_requests_can_arrive_together(client):
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(
            lambda _: client.get("/api/me", headers={"X-Dev-User": "all-at-once"}).status_code, range(16)))
    assert set(results) == {200}


def test_an_email_grants_nothing(client, clerk_mode, db):  # noqa: F811
    me(client, token(sub="user_real_admin", primaryEmail="boss@example.com"))
    change(db, "user_real_admin", role="admin")
    assert me(client, token(sub="user_real_admin")).json()["role"] == "admin"
    assert me(client, token(sub="user_impostor", primaryEmail="boss@example.com")).json()["role"] == "student"


def test_suspended_accounts_are_refused_everywhere(client, db):
    h = {"X-Dev-User": "trouble"}
    assert client.get("/api/stats", headers=h).status_code == 200
    change(db, "trouble", status="suspended")
    for path in ("/api/me", "/api/stats", "/api/study/next", "/api/coach/history"):
        res = client.get(path, headers=h)
        assert (res.status_code, res.json()["detail"]) == (403, "account_suspended")
    change(db, "trouble", status="active")
    assert client.get("/api/stats", headers=h).status_code == 200


def test_tiers_end_on_their_own():
    soon, past = utcnow() + timedelta(minutes=1), utcnow() - timedelta(minutes=1)
    assert accounts.tier(Account(granted_tier="complimentary")) == "complimentary"
    assert accounts.tier(Account(granted_tier="complimentary", granted_until=soon)) == "complimentary"
    assert accounts.tier(Account(granted_tier="complimentary", granted_until=past)) == "free"
    assert accounts.tier(Account()) == "free"


@pytest.fixture
def admin_route(client):
    """A route only admins may use (the real ones come with the admin page)."""
    small = FastAPI()

    @small.get("/admin", dependencies=[Depends(auth.require_admin)])
    def admin():
        return {"ok": True}

    with TestClient(small) as c:
        yield lambda bearer=None, user=None: c.get("/admin", headers=(
            {"Authorization": f"Bearer {bearer}"} if bearer else {"X-Dev-User": user} if user else {}))


def test_only_admins_reach_admin_routes(admin_route, client, clerk_mode, db):  # noqa: F811
    bearer = token(sub="user_student")
    assert admin_route().status_code == 401
    res = admin_route(bearer)
    assert (res.status_code, res.json()["detail"]) == (403, "admin_only")
    change(db, "user_student", role="admin")
    assert admin_route(bearer).status_code == 200
    change(db, "user_student", status="suspended")
    assert admin_route(bearer).status_code == 403


def test_the_setting_beats_the_database(admin_route, client, clerk_mode, db, monkeypatch):  # noqa: F811
    """However the owner's account is changed, they can still get in and fix it."""
    bearer = token(sub="user_the_owner")
    monkeypatch.setattr(get_settings(), "admin_user_ids", ["user_the_owner"])
    assert me(client, bearer).json()["role"] == "admin"
    change(db, "user_the_owner", role="student", status="suspended")
    assert admin_route(bearer).status_code == 200
    monkeypatch.setattr(get_settings(), "admin_user_ids", [])
    assert admin_route(bearer).status_code == 403


def test_the_default_dev_user_is_an_admin_only_in_dev_mode(admin_route, client, monkeypatch, request):
    assert admin_route(user="dev-user").status_code == 200
    assert admin_route(user="someone-else").status_code == 403
    request.getfixturevalue("clerk_mode")
    assert admin_route(token(sub="dev-user")).status_code == 403


@pytest.mark.parametrize("value, ids", [
    ('["user_a", "user_b"]', ["user_a", "user_b"]),
    ("user_a, user_b", ["user_a", "user_b"]),
    ("[user_a]", ["user_a"]),           # not valid JSON, but clear enough
    ('"user_a"', ["user_a"]),
    ("", []),
    ("[]", []),
])
def test_admin_ids_never_stop_the_app_from_starting(monkeypatch, value, ids):
    monkeypatch.setenv("GRE_ADMIN_USER_IDS", value)
    assert Settings(_env_file=None).admin_user_ids == ids
