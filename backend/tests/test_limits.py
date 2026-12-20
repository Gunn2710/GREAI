"""How much Claude each tier gets, and that the limits can't be beaten."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Account, AIUsage, Card, IssuedItem, Word, utcnow
from app.services import accounts, ai, limits, tiers
from tests.test_api import FakeClaude, _coach, _text, headers


MONDAY = utcnow().weekday()  # days ago


@pytest.fixture
def person(client, db):  # `client` starts the app, which creates the tables
    """Makes someone on a tier, with the AI requests they've already used: {days ago: requests}."""
    db.execute(delete(AIUsage))  # the site-wide count sees everyone
    db.commit()

    def make(user_id, tier=None, used=None, until=None, extra=0):
        db.merge(Account(user_id=user_id, granted_tier=tier, granted_until=until, extra_requests=extra,
                         asking=False, asked_at=None))
        for days_ago, requests in (used or {}).items():
            db.add(AIUsage(user_id=user_id, day=utcnow().date() - timedelta(days=days_ago), requests=requests,
                           input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0))
        db.commit()
        return user_id
    return make


def used(user_id) -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.coalesce(func.sum(AIUsage.requests), 0)).where(AIUsage.user_id == user_id))


def spend(user_id, **kwargs):
    """One request that reaches Claude."""
    with SessionLocal() as db, limits.metered(db, user_id, **kwargs) as meter:
        meter.add(None)


def refused(user_id, **kwargs) -> str:
    with pytest.raises(HTTPException) as err:
        spend(user_id, **kwargs)
    assert err.value.status_code == 429
    return err.value.detail


@pytest.mark.parametrize("tier, earlier, left", [
    (None, {}, 3),                 # Free: 3 a week...
    (None, {MONDAY: 2}, 1),        # ...counting from Monday
    (None, {MONDAY + 1: 50}, 3),   # last week doesn't matter
    ("plus", {1: 30}, 30),         # 30 a day, so yesterday doesn't matter
    ("plus", {0: 12}, 18),
    ("complimentary", {0: 5}, 55),
])
def test_each_tier_has_its_own_limit(person, db, tier, earlier, left):
    who = person("tiered", tier, earlier)
    assert limits.remaining(db, who) == left


@pytest.mark.parametrize("tier, days_left, plan", [
    (None, None, {"tier": "free", "until": None, "ai": {"limit": 3, "remaining": 1, "period": "week"}}),
    ("plus", 5, {"tier": "plus", "until": 4, "ai": {"limit": 30, "remaining": 28, "period": "day"}}),
    ("plus", -1, {"tier": "free", "until": None, "ai": {"limit": 3, "remaining": 1, "period": "week"}}),
    ("complimentary", None, {"tier": "complimentary", "until": None, "ai": {"limit": 60, "remaining": 58, "period": "day"}}),
])
def test_everyone_can_see_their_plan(client, person, tier, days_left, plan):
    """`until` is the last full day, so a grant that ends at midnight in 5 days lasts through day 4."""
    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    who = person("plan-viewer", tier, {0: 2}, until=today + timedelta(days=days_left) if days_left else None)
    plan = plan | {"ai": plan["ai"] | {"extra": 0, "asking": False, "can_ask": True}}
    if plan["until"]:
        plan = plan | {"until": (today + timedelta(days=plan["until"])).date().isoformat()}
    assert client.get("/api/me/plan", headers=headers(who)).json() == plan
    history = client.get("/api/coach/history", headers=headers(who)).json()
    assert history == {"messages": []} | plan["ai"]


def test_a_mnemonic_says_how_many_requests_are_left(client, person, monkeypatch):
    who = person("mnemonist")

    async def mnemonic(word):
        limits.current_meter.get().add(None)
        return "Sounds like..."

    monkeypatch.setattr(ai.claude, "mnemonic", mnemonic)
    res = client.post("/api/words/1/mnemonic", headers=headers(who))
    assert res.json() == {"mnemonic": "Sounds like...", "remaining": 2}


def test_free_gets_three_requests_and_then_no_more(client, person, monkeypatch):
    who = person("free-user")
    monkeypatch.setattr(ai.claude, "_turn", FakeClaude(*[_text("ok")] * 3))
    assert [_coach(client, headers(who), "hi").json()["remaining"] for _ in range(3)] == [2, 1, 0]
    message = "You've used this week's 3 AI requests. They reset on Monday at midnight UTC."
    for res in (_coach(client, headers(who), "hi"), client.post("/api/words/1/mnemonic", headers=headers(who))):
        assert (res.status_code, res.json()["detail"]) == (429, message)
    # The rest of the app still works, and so does the saved chat.
    history = client.get("/api/coach/history", headers=headers(who)).json()
    assert len(history["messages"]) == 6 and history["remaining"] == 0
    assert client.get("/api/study/next", headers=headers(who)).status_code == 200


def test_a_tier_that_ended_falls_back_to_free(person, db):
    who = person("lapsed", "plus", {0: 10}, until=utcnow() - timedelta(minutes=1))
    assert limits.remaining(db, who) == 0
    assert "this week's 3" in refused(who)


def test_the_week_starts_on_monday(person, db, monkeypatch):
    who = person("weekly")
    sunday = datetime(2026, 12, 20, 23, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(limits, "utcnow", lambda: sunday)
    for _ in range(3):
        spend(who)
    assert limits.remaining(db, who) == 0
    monkeypatch.setattr(limits, "utcnow", lambda: sunday + timedelta(minutes=1))
    assert limits.remaining(db, who) == 3


def test_extras_are_used_after_the_weeks_own_and_dont_expire(person, db, monkeypatch):
    who = person("extra", extra=2)
    now = utcnow()
    assert limits.remaining(db, who) == 5
    for left in (4, 3, 2, 1, 0):
        spend(who)
        assert limits.remaining(db, who) == left
    assert "this week's 3" in refused(who)
    who = person("extra-later", extra=2)
    monkeypatch.setattr(limits, "utcnow", lambda: now + timedelta(days=7))
    assert limits.remaining(db, who) == 5


def test_an_extra_request_that_fails_is_given_back(person, db):
    who = person("extra-unlucky", None, {0: 3}, extra=1)
    with pytest.raises(ai.AIUnavailable):
        with limits.metered(db, who):
            raise ai.AIUnavailable("AI is busy, try again shortly")
    assert (limits.remaining(db, who), used(who)) == (1, 3)


def test_extras_still_work_when_the_shared_total_has_run_out(person, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_free_daily_total", 0)
    who = person("extra-shared", extra=1)
    spend(who)
    assert "for everyone today" in refused(who)


def ask(client, who):
    return client.post("/api/me/ask-for-more", headers=headers(who))


def test_asking_for_more(client, person, db, monkeypatch):
    who = person("asker", None, {0: 2})
    assert ask(client, who).status_code == 409  # one left
    spend(who)
    for _ in range(2):  # twice is the same as once
        res = ask(client, who)
        assert (res.status_code, res.json()["asking"], res.json()["can_ask"]) == (200, True, False)
    give = lambda n: client.post(f"/api/admin/people/{who}/extra", headers=headers("dev-user"), json={"requests": n})
    assert give(0).json()["asked_at"] is None  # declined
    again = ask(client, who)
    assert again.status_code == 409 and "Monday" in again.json()["detail"]
    # A new week's own requests come first; once they're gone they may ask again.
    later = utcnow() + timedelta(days=7)
    monkeypatch.setattr(limits, "utcnow", lambda: later)
    assert ask(client, who).status_code == 409
    for _ in range(3):
        spend(who)
    assert ask(client, who).json()["asking"] is True
    assert give(4).json()["extra_requests"] == 4
    assert limits.allowance(db, who) == {"limit": 3, "period": "week", "remaining": 4, "extra": 4,
                                         "asking": False, "can_ask": False}


def test_zero_means_no_limit_only_for_complimentary(person, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_daily_limit", 0)
    assert limits.remaining(db, person("friend", "complimentary", {0: 500})) is None
    assert limits.remaining(db, person("payer", "plus", {0: 500})) == 0
    assert limits.remaining(db, person("visitor", None, {0: 500})) == 0


@pytest.mark.parametrize("tier, extra, limit", [(None, 0, 3), (None, 4, 7), ("plus", 0, 30)])
def test_many_requests_at_once_cant_beat_the_limit(person, tier, extra, limit):
    who = person("greedy", tier, extra=extra)

    def attempt(_):
        try:
            spend(who)
            return 1
        except HTTPException:
            return 0

    with ThreadPoolExecutor(5) as pool:  # as many as the connection pool allows comfortably
        assert sum(pool.map(attempt, range(limit + 10))) == limit
    assert used(who) == limit


def test_a_request_that_fails_before_claude_answers_is_given_back(person, db):
    who = person("unlucky")
    with pytest.raises(ai.AIUnavailable):
        with limits.metered(db, who):
            raise ai.AIUnavailable("AI is busy, try again shortly")
    with limits.metered(db, who):
        pass  # e.g. a sentence too short to need Claude
    assert used(who) == 0


@pytest.mark.parametrize("hang_up", [GeneratorExit, asyncio.CancelledError])
def test_hanging_up_still_counts(person, db, hang_up):
    who = person("sneaky")
    with pytest.raises(hang_up):
        with limits.metered(db, who):
            raise hang_up
    assert used(who) == 1


def test_hanging_up_on_the_coach_still_counts(client, person, monkeypatch):
    """The same through the real code: the reader goes away after the first words."""
    from app.services import coach

    who = person("sneaky-reader", "plus")
    monkeypatch.setattr(ai.claude, "_turn", FakeClaude(_text("A long reply...")))

    async def read_a_little():
        with SessionLocal() as db:
            events = coach.chat_events(db, who, "hi")
            assert (await anext(events))["type"] == "text"
            await events.aclose()

    asyncio.run(read_a_little())
    assert used(who) == 1


def test_free_accounts_share_a_daily_total(person, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_free_daily_total", 4)
    first, second = person("free-1"), person("free-2")
    person("yesterday", None, {1: 3})           # only today counts
    payer = person("not-free", "plus", {0: 9})  # and only free accounts
    for who in (first, first, first, second):
        spend(who)
    assert "for everyone today" in refused(second)
    spend(payer)
    monkeypatch.setattr(get_settings(), "ai_free_daily_total", 0)
    assert "for everyone today" in refused(person("free-3"))


def test_the_query_for_free_accounts_matches_the_rule(person, db):
    later, earlier = utcnow() + timedelta(hours=1), utcnow() - timedelta(hours=1)
    people = [person(f"rule-{i}", tier, until=until) for i, (tier, until) in enumerate(
        (t, u) for t in (None, "free", "plus", "complimentary") for u in (None, later, earlier))]
    by_query = set(db.scalars(select(Account.user_id).where(accounts.on_free_tier())))
    for who in people:
        assert (who in by_query) == (accounts.tier(db.get(Account, who)) == tiers.FREE), who


def test_free_is_never_asked_for_sentences(client, person, db, monkeypatch):
    """Claude grades those, so they'd use up the free requests without being chosen."""
    monkeypatch.setattr(ai.claude.settings, "ai_enabled", True)
    for tier, expected in ((None, False), ("plus", True), ("complimentary", True)):
        who = person(f"writer-{tier}", tier)
        assert limits.sentences_allowed(db, who) is expected
    who = person("writer-None")
    word = db.scalar(select(Word).limit(1))
    # A card at the depth where sentences are the usual question.
    db.add(Card(user_id=who, word_id=word.id, state=2, depth=3, stability=1.0, difficulty=5.0, reps=9,
                due=utcnow() - timedelta(days=1), last_review=utcnow() - timedelta(days=2), origin="study"))
    db.commit()
    seen = {client.get("/api/study/next", headers=headers(who)).json()["item"]["item_type"] for _ in range(25)}
    assert "usage" not in seen


def test_saved_up_sentences_cant_get_around_the_limit(client, person, db, monkeypatch):
    """One already on screen is graded a little past the limit, but not any number of them."""
    who = person("hoarder", "plus", {0: 30})
    graded = []

    async def check(word, sentence):
        limits.current_meter.get().add(None)
        graded.append(sentence)
        return {"correct": True, "score": 1.0, "feedback": "Good.", "improved_sentence": sentence}

    monkeypatch.setattr(ai.claude, "check_usage", check)
    words = db.scalars(select(Word).order_by(Word.id).limit(8)).all()
    for w in words:
        db.add(Card(user_id=who, word_id=w.id, state=2, depth=3, stability=1.0, difficulty=5.0, due=utcnow()))
        db.add(IssuedItem(id=f"hoard-{w.id}", user_id=who, section="verbal", item_type="usage", word_id=w.id,
                          payload={}, answer={}))
    db.commit()
    codes = [client.post(f"/api/study/items/hoard-{w.id}/answer", headers=headers(who), json={
        "response": {"sentence": f"The word {w.lemma} fits here nicely."}, "response_ms": 900}).status_code for w in words]
    assert codes == [200] * limits.SENTENCE_GRACE + [429] * (8 - limits.SENTENCE_GRACE)
    assert len(graded) == limits.SENTENCE_GRACE


def test_other_questions_never_touch_the_ai_count(client, person):
    who = person("clicker")
    item = client.get("/api/study/next?format=flashcard", headers=headers(who)).json()["item"]
    assert client.post(f"/api/study/items/{item['id']}/answer", headers=headers(who), json={
        "response": {"known": True, "rating": 3}, "response_ms": 900}).status_code == 200
    with SessionLocal() as db:
        assert db.get(AIUsage, (who, utcnow().date())) is None
