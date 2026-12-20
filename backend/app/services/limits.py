"""Limits on Claude requests, and what each request cost.

A "request" is one thing the student asked for (a coach message, a mnemonic,
a graded sentence), however many API calls it took. How many someone gets
depends on their tier (services/tiers.py). Tokens are recorded too, including
prompt-cache reads and writes, so the cost per student is visible.

A request is counted before Claude is called, and given back if it fails before
Claude answers. So sending many at once, or hanging up halfway through a reply,
doesn't get around the limit.
"""
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Account, AIUsage, utcnow
from app.services import accounts, tiers

# A sentence already on screen is still graded a little past the limit, but not endlessly:
# someone could collect questions first and answer them all afterwards.
SENTENCE_GRACE = 5

FREE_LOCK = 7_203_001  # any fixed number: one at a time through the site-wide count


class Meter:
    """Adds up the API calls and tokens of one student request."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = self.output_tokens = self.cache_read_tokens = self.cache_write_tokens = 0

    def add(self, usage) -> None:
        self.calls += 1
        if usage is None:
            return
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0


# The meter for the request in progress (see ai.ClaudeService._record).
current_meter: ContextVar[Meter | None] = ContextVar("current_meter", default=None)


def _tier_name(db: Session, user_id: str) -> str:
    account = db.get(Account, user_id)
    return accounts.tier(account) if account else tiers.FREE


def _used(db: Session, *where) -> int:
    return db.scalar(select(func.coalesce(func.sum(AIUsage.requests), 0)).where(*where))


def _left(db: Session, user_id: str, tier: tiers.Tier) -> int | None:
    """Requests this person has left (below 0 if they went over), or None when there is no limit."""
    left = []
    if tier.per_day is not None:
        left.append(tier.per_day - _used(db, AIUsage.user_id == user_id, AIUsage.day == utcnow().date()))
    if tier.in_total is not None:
        left.append(tier.in_total - _used(db, AIUsage.user_id == user_id))
    return min(left, default=None)


def _refusal(db: Session, user_id: str, grace: int = 0) -> str | None:
    """Why this person can't make another request now, or None if they can."""
    name = _tier_name(db, user_id)
    tier = tiers.get(name)
    left = _left(db, user_id, tier)
    if left is not None and left + grace <= 0:
        if tier.in_total is not None:
            return f"You've used your {tier.in_total} free AI requests."
        return f"You've used today's {tier.per_day} AI requests. They reset at midnight UTC."
    if name == tiers.FREE:
        # All free accounts share a daily total, so signing up many times can't run up the bill.
        today = _used(db, AIUsage.day == utcnow().date(),
                      AIUsage.user_id.in_(select(Account.user_id).where(accounts.on_free_tier())))
        if today >= get_settings().ai_free_daily_total:
            return "Free AI requests have run out for everyone today. Please try again tomorrow."
    return None


def remaining(db: Session, user_id: str) -> int | None:
    """Requests left, today or in total depending on the tier; None when there is no limit."""
    left = _left(db, user_id, tiers.get(_tier_name(db, user_id)))
    return None if left is None else max(0, left)


def allowance(db: Session, user_id: str) -> dict:
    """The limit and what's left of it, to show. `period` says whether it's per day or in total."""
    tier = tiers.get(_tier_name(db, user_id))
    in_total = tier.in_total is not None
    return {"limit": tier.in_total if in_total else tier.per_day, "period": "total" if in_total else "day",
            "remaining": remaining(db, user_id)}


def sentences_allowed(db: Session, user_id: str) -> bool:
    """Whether Vocab may serve a question that Claude has to grade."""
    return tiers.get(_tier_name(db, user_id)).sentences and _refusal(db, user_id) is None


def require(db: Session, user_id: str, grace: int = 0) -> None:
    """Refuse a new request once the limit is used up."""
    if refusal := _refusal(db, user_id, grace):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, refusal)


def _reserve(db: Session, user_id: str, grace: int) -> date:
    """Count a request now, if the limit allows it. Returns the day it was counted on."""
    # One at a time per person, so two requests can't both take the last one. The locks
    # are held only until the commit below, not while Claude replies.
    db.execute(select(Account.user_id).where(Account.user_id == user_id).with_for_update())
    if _tier_name(db, user_id) == tiers.FREE:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": FREE_LOCK})
    try:
        require(db, user_id, grace)
    except HTTPException:
        db.rollback()
        raise
    day = utcnow().date()
    db.execute(
        insert(AIUsage).values(user_id=user_id, day=day, requests=1)
        .on_conflict_do_update(index_elements=["user_id", "day"], set_={"requests": AIUsage.requests + 1})
    )
    db.commit()
    return day


def _settle(db: Session, user_id: str, day: date, meter: Meter, give_back: bool) -> None:
    """Record what the request cost, or give it back if Claude was never reached."""
    changes = {name: getattr(AIUsage, name) + getattr(meter, name)
               for name in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
    if give_back and not meter.calls:
        changes = {"requests": AIUsage.requests - 1}
    db.execute(update(AIUsage).where(AIUsage.user_id == user_id, AIUsage.day == day).values(changes)
               .execution_options(synchronize_session=False))
    db.commit()


@contextmanager
def metered(db: Session, user_id: str, grace: int = 0) -> Iterator[Meter]:
    """Run one student request: refuse it past the limit, count it, then record what it used."""
    day = _reserve(db, user_id, grace)
    meter = Meter()
    token = current_meter.set(meter)
    # Only for errors and work that didn't need Claude. If the student hangs up (which isn't
    # an Exception: CancelledError or GeneratorExit), Claude may already be charging for it.
    give_back = False
    try:
        yield meter
        give_back = True
    except Exception:
        give_back = True
        raise
    finally:
        _settle(db, user_id, day, meter, give_back)
        current_meter.reset(token)
