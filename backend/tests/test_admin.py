"""The admin routes: what they show, what they change, and who may use them."""
from datetime import timedelta, timezone

import pytest
from sqlalchemy import delete

from app.config import get_settings
from app.models import Account, AIUsage, CoachMessage, CoachNote, Word, WordSentence, utcnow
from app.services import people
from tests.test_api import headers

ADMIN = headers("dev-user")  # the default dev user is an admin


@pytest.fixture
def someone(client, db):
    def make(user_id, **values):
        client.get("/api/me", headers=headers(user_id))
        account = db.get(Account, user_id, populate_existing=True)
        for key, value in values.items():
            setattr(account, key, value)
        db.commit()
        return user_id
    return make


def find(client, search):
    return client.get("/api/admin/people", params={"search": search}, headers=ADMIN).json()


def put(client, user_id, what, body, by=ADMIN):
    return client.put(f"/api/admin/people/{user_id}/{what}", json=body, headers=by)


def tier_of(client, user_id):
    return client.get("/api/me", headers=headers(user_id)).json()["tier"]


def test_students_are_refused(client, someone):
    target, student = someone("adm-target"), headers(someone("adm-student"))
    assert client.get("/api/admin/people", headers=student).status_code == 403
    assert put(client, target, "tier", {"tier": "plus"}, by=student).status_code == 403
    assert put(client, target, "status", {"status": "suspended"}, by=student).status_code == 403
    assert client.post("/api/admin/people/adm-student/extra", json={"requests": 50}, headers=student).status_code == 403
    assert put(client, "adm-student", "tier", {"tier": "plus"}, by=student).status_code == 403
    assert find(client, target)["people"][0]["status"] == "active"


def test_the_list_shows_accounts_and_ai_totals(client, db, someone):
    who = someone("adm-listed", email="Listed@Example.com")
    today = utcnow().date()
    db.execute(delete(AIUsage).where(AIUsage.user_id == who))
    for days_ago, n in ((0, 2), (29, 3), (30, 10)):
        db.add(AIUsage(user_id=who, day=today - timedelta(days=days_ago), requests=n, input_tokens=0,
                       output_tokens=0, cache_read_tokens=0, cache_write_tokens=0))
    db.commit()
    for search in ("listed@example", "adm-listed"):  # by email, ignoring case, or by id
        res = find(client, search)
        assert res["total"] == 1
        person = res["people"][0]
        assert (person["user_id"], person["email"], person["role"]) == (who, "Listed@Example.com", "student")
        assert person["ai_requests"] == {"today": 2, "last_30_days": 5, "total": 15}
    assert find(client, "adm%listed") == {"people": [], "total": 0}  # % is an ordinary character
    assert find(client, "adm_listed")["total"] == 0


def test_nothing_private_is_shown(client, db, someone):
    """Only these fields, and nothing the person wrote."""
    who = someone("adm-private")
    secret = "zebra-marmalade"
    word = db.query(Word).first()
    db.add_all([CoachMessage(user_id=who, role="user", content=secret), CoachNote(user_id=who, text=secret),
                WordSentence(user_id=who, word_id=word.id, sentence=secret)])
    db.commit()
    replies = [client.get("/api/admin/people", headers=ADMIN, params={"search": who}),
               put(client, who, "tier", {"tier": "plus"}), put(client, who, "status", {"status": "active"})]
    assert all(r.status_code == 200 and secret not in r.text for r in replies)
    assert set(replies[0].json()["people"][0]) == {
        "user_id", "email", "role", "status", "tier", "tier_until", "joined", "last_seen", "ai_requests",
        "extra_requests", "asked_at"}


def test_a_long_list_is_cut_short_and_says_so(client, someone, monkeypatch):
    for i in range(4):
        someone(f"adm-many-{i}", last_seen_at=utcnow() - timedelta(days=10 - i))
    monkeypatch.setattr(people, "PAGE", 3)
    res = find(client, "adm-many")
    assert res["total"] == 4
    assert [p["user_id"] for p in res["people"]] == ["adm-many-3", "adm-many-2", "adm-many-1"]  # latest first


def test_changing_a_tier(client, db, someone):
    who = someone("adm-tier")
    assert tier_of(client, who) == "complimentary"
    today = utcnow().date()
    res = put(client, who, "tier", {"tier": "plus", "until": today.isoformat()})
    assert (res.json()["tier"], res.json()["tier_until"]) == ("plus", today.isoformat())
    assert tier_of(client, who) == "plus"
    assert find(client, who)["people"][0]["tier_until"] == today.isoformat()  # also once read back
    until = db.get(Account, who, populate_existing=True).granted_until.astimezone(timezone.utc)
    assert (until.date(), until.hour) == (today + timedelta(days=1), 0)  # the whole last day counts
    res = put(client, who, "tier", {"tier": "free", "until": today.isoformat()})
    assert (res.json()["tier"], res.json()["tier_until"]) == ("free", None)
    assert tier_of(client, who) == "free"
    assert put(client, who, "tier", {"tier": "complimentary"}).json()["tier_until"] is None


def test_people_asking_for_more_come_first(client, db, someone):
    for who, asking in (("adm-ask-a", False), ("adm-ask-b", True), ("adm-ask-c", False)):
        someone(who, asking=asking, asked_at=utcnow() if asking else None, last_seen_at=utcnow())
    me = client.get("/api/me", headers=ADMIN).json()
    first = find(client, "adm-ask")["people"][0]
    assert first["user_id"] == "adm-ask-b" and first["asked_at"]

    def give(n):
        return client.post("/api/admin/people/adm-ask-b/extra", json={"requests": n}, headers=ADMIN)

    assert give(10).json()["extra_requests"] == 10
    assert client.get("/api/me", headers=ADMIN).json()["waiting"] == me["waiting"] - 1
    assert give(5).json()["extra_requests"] == 15  # added to what they have, asked for or not
    assert give(-1).status_code == 422 and give(501).status_code == 422
    assert "waiting" not in client.get("/api/me", headers=headers("adm-ask-a")).json()


def test_bad_changes_are_refused(client, someone):
    who = someone("adm-bad")
    yesterday = (utcnow().date() - timedelta(days=1)).isoformat()
    assert put(client, who, "tier", {"tier": "plus", "until": yesterday}).status_code == 400
    assert put(client, who, "tier", {"tier": "gold"}).status_code == 422
    assert put(client, who, "tier", {"tier": "plus", "until": "9999-12-31"}).status_code == 422
    assert put(client, who, "status", {"status": "deleted"}).status_code == 422
    assert put(client, "adm-nobody", "tier", {"tier": "plus"}).status_code == 404
    assert tier_of(client, who) == "complimentary"


def test_suspending_and_restoring(client, someone):
    who = someone("adm-suspend")
    assert put(client, who, "status", {"status": "suspended"}).json()["status"] == "suspended"
    assert client.get("/api/stats", headers=headers(who)).json()["detail"] == "account_suspended"
    assert put(client, who, "status", {"status": "active"}).json()["status"] == "active"
    assert client.get("/api/stats", headers=headers(who)).status_code == 200


def test_admins_cant_lock_out_themselves_or_the_owner(client, someone, monkeypatch):
    second = headers(someone("adm-second", role="admin"))
    assert put(client, "adm-second", "status", {"status": "suspended"}, by=second).status_code == 400
    owner = someone("adm-owner")
    monkeypatch.setattr(get_settings(), "admin_user_ids", [owner])
    assert put(client, owner, "status", {"status": "suspended"}, by=second).status_code == 400
    assert client.get("/api/admin/people", headers=headers(owner)).status_code == 200
