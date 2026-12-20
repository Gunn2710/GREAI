"""Clerk session-token verification, with a locally generated RSA key standing
in for Clerk's signing key (its JWKS endpoint is stubbed)."""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import auth
from app.config import Settings, get_settings

ISSUER = "https://clerk.example.test"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
ORIGIN = "http://localhost:5173"


def make_key(kid: str):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private, jwk


CLERK_KEY, CLERK_JWK = make_key("clerk-key-1")
OTHER_KEY, _ = make_key("clerk-key-1")  # same key id, different key: forged signature


def token(sub="user_2abc", key=CLERK_KEY, kid="clerk-key-1", **overrides) -> str:
    now = int(time.time())
    claims = {"sub": sub, "iss": ISSUER, "iat": now, "nbf": now, "exp": now + 60, "azp": ORIGIN}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


@pytest.fixture
def clerk_mode(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_mode", "clerk")
    monkeypatch.setattr(settings, "clerk_jwks_url", JWKS_URL)
    monkeypatch.setattr(settings, "clerk_issuer", ISSUER)
    monkeypatch.setattr(settings, "clerk_authorized_parties", [ORIGIN])
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: {"keys": [CLERK_JWK]})
    auth._jwks_client.cache_clear()
    yield
    auth._jwks_client.cache_clear()


def profile(client, bearer: str | None, dev_user: str | None = None):
    headers = {}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    if dev_user:
        headers["X-Dev-User"] = dev_user
    return client.get("/api/me/profile", headers=headers)


def test_valid_token_identifies_the_user(client, clerk_mode):
    assert profile(client, token(sub="user_alice")).status_code == 200
    assert auth._verify_clerk_token(token(sub="user_alice"))["sub"] == "user_alice"


@pytest.mark.parametrize("bad", [
    token(exp=int(time.time()) - 120),             # expired (beyond leeway)
    token(iss="https://evil.example.test"),        # wrong issuer
    token(azp="https://evil.example.test"),        # minted for another site
    token(key=OTHER_KEY),                          # forged signature
    token(kid="unknown-key"),                      # key Clerk never published
    token(sub=None),                               # no subject
    "not-a-jwt",
])
def test_bad_tokens_are_rejected(client, clerk_mode, bad):
    assert profile(client, bad).status_code == 401


def test_small_clock_skew_is_tolerated(client, clerk_mode):
    assert profile(client, token(exp=int(time.time()) - 2)).status_code == 200


def test_token_without_azp_is_accepted(client, clerk_mode):
    assert profile(client, token(azp=None)).status_code == 200


def test_dev_header_is_ignored_in_clerk_mode(client, clerk_mode):
    assert profile(client, None, dev_user="anyone").status_code == 401


def test_clerk_unreachable_is_503(client, clerk_mode, monkeypatch):
    def boom(self):
        raise jwt.PyJWKClientConnectionError("down")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", boom)
    auth._jwks_client.cache_clear()
    assert profile(client, token()).status_code == 503


def test_users_are_isolated_by_token(client, clerk_mode):
    a = client.put("/api/me/profile", json={"daily_new_words": 3},
                   headers={"Authorization": f"Bearer {token(sub='user_a')}"})
    b = profile(client, token(sub="user_b"))
    assert a.json()["daily_new_words"] == 3
    assert b.json()["daily_new_words"] != 3


# --- Approved accounts (GRE_ALLOWED_EMAILS) --------------------------------------

@pytest.fixture
def approved_only(clerk_mode, monkeypatch):
    monkeypatch.setattr(get_settings(), "allowed_emails", ["Owner@Example.com"])


def me(client, bearer):
    return client.get("/api/me", headers={"Authorization": f"Bearer {bearer}"})


def test_approved_email_gets_in(client, approved_only):
    res = me(client, token(sub="user_owner", primaryEmail="owner@example.com"))  # case-insensitive
    assert res.status_code == 200 and res.json()["user_id"] == "user_owner"


@pytest.mark.parametrize("claims", [
    {"primaryEmail": "stranger@example.com"},   # signed in, but not approved
    {},                                          # token without the email claim
    {"primaryEmail": ""},
])
def test_unapproved_accounts_are_refused(client, approved_only, claims):
    res = me(client, token(sub="user_other", **claims))
    assert res.status_code == 403
    assert res.json()["detail"] == "account_not_approved"
    # ...on every endpoint, not just /api/me
    bearer = {"Authorization": f"Bearer {token(sub='user_other', **claims)}"}
    assert client.get("/api/stats", headers=bearer).status_code == 403
    assert client.get("/api/study/next", headers=bearer).status_code == 403


def test_invalid_token_is_still_401_not_403(client, approved_only):
    assert me(client, token(key=OTHER_KEY, primaryEmail="owner@example.com")).status_code == 401


def test_no_list_means_any_signed_in_user(client, clerk_mode):
    assert me(client, token(sub="user_any", primaryEmail="anyone@example.com")).status_code == 200


def test_list_is_ignored_in_dev_mode(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "allowed_emails", ["owner@example.com"])
    assert client.get("/api/me", headers={"X-Dev-User": "dev"}).status_code == 200


# --- Open sign-up (GRE_SIGNUP) ---------------------------------------------------

def test_open_sign_up_lets_anyone_in_on_free(client, approved_only, monkeypatch):
    monkeypatch.setattr(get_settings(), "signup", "open")
    stranger = me(client, token(sub="user_stranger", primaryEmail="stranger@example.com"))
    assert (stranger.status_code, stranger.json()["tier"], stranger.json()["role"]) == (200, "free", "student")
    assert me(client, token(sub="user_no_email")).json()["tier"] == "free"
    assert me(client, token(key=OTHER_KEY)).status_code == 401  # a valid sign-in is still needed


def test_an_approved_email_earns_nothing_once_sign_up_is_open(client, approved_only, monkeypatch):
    """Someone could sign up with it, so it mustn't bring the approved person's access."""
    owner = token(sub="user_real_owner", primaryEmail="owner@example.com")
    assert me(client, owner).json()["tier"] == "complimentary"
    monkeypatch.setattr(get_settings(), "signup", "open")
    assert me(client, token(sub="user_copycat", primaryEmail="owner@example.com")).json()["tier"] == "free"
    assert me(client, owner).json()["tier"] == "complimentary"  # people from before keep what they had


def test_pausing_stops_new_people_only(client, approved_only, monkeypatch):
    monkeypatch.setattr(get_settings(), "signup", "open")
    joined = token(sub="user_joined_while_open", primaryEmail="joined@example.com")
    assert me(client, joined).status_code == 200
    monkeypatch.setattr(get_settings(), "signup", "paused")
    assert me(client, joined).status_code == 200
    for email in ("late@example.com", "owner@example.com"):  # not even an approved email
        late = me(client, token(sub="user_late", primaryEmail=email))
        assert (late.status_code, late.json()["detail"]) == (403, "signups_paused")
    monkeypatch.setattr(get_settings(), "admin_user_ids", ["user_owner_new_id"])
    assert me(client, token(sub="user_owner_new_id")).json()["role"] == "admin"  # never locked out


def test_invite_is_the_default_and_uses_the_list(client, approved_only):
    assert Settings(_env_file=None).signup == "invite"
    assert me(client, token(sub="user_uninvited", primaryEmail="stranger@example.com")).status_code == 403


SAFE = dict(
    auth_mode="clerk",
    clerk_jwks_url=JWKS_URL, clerk_issuer=ISSUER, allowed_emails=["me@example.test"],
)


def test_default_auth_mode_is_clerk(monkeypatch):
    monkeypatch.delenv("GRE_AUTH_MODE", raising=False)
    assert Settings(_env_file=None).auth_mode == "clerk"


@pytest.mark.parametrize("unsafe", [
    {"auth_mode": "dev"},          # anyone could claim any user
    {"allowed_emails": []},        # any Clerk account could use the app (and Claude)
    {"clerk_issuer": None},        # tokens can't be verified
    {"signup": "open", "auth_mode": "dev"},  # open sign-up still means signing in
])
def test_vercel_refuses_unsafe_settings(monkeypatch, unsafe):
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(ValueError, match="Unsafe settings for a Vercel deployment"):
        Settings(_env_file=None, **{**SAFE, **unsafe})


@pytest.mark.parametrize("signup", ["open", "paused"])
def test_vercel_accepts_open_sign_up_without_a_list(monkeypatch, signup):
    monkeypatch.setenv("VERCEL", "1")
    assert Settings(_env_file=None, **{**SAFE, "allowed_emails": [], "signup": signup}).signup == signup


def test_vercel_accepts_its_own_urls_as_authorized_parties(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "gre.example.test")
    monkeypatch.setenv("VERCEL_URL", "gre-abc123.vercel.app")
    s = Settings(_env_file=None, **SAFE, clerk_authorized_parties=["https://gre.example.test"])
    assert s.clerk_authorized_parties == ["https://gre.example.test", "https://gre-abc123.vercel.app"]


def test_local_dev_mode_still_allowed(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    assert Settings(_env_file=None, **{**SAFE, "auth_mode": "dev", "allowed_emails": []}).auth_mode == "dev"
