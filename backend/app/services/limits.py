"""Limits on Claude requests, and what each request cost.

A "request" is one thing the student asked for (a coach message, a mnemonic,
a graded sentence), however many API calls it took. How many someone gets
depends on their tier (services/tiers.py). Tokens are recorded too, including
prompt-cache reads and writes, so the cost per student is visible.

Past that, someone can ask for more and an admin can give them extra requests
(services/people.py). Extras don't expire, and are used only once the tier's
own requests have run out.

A request is counted before Claude is called, and given back if it fails before
Claude answers. So sending many at once, or hanging up halfway through a reply,
doesn't get around the limit.
"""
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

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


def _period_start(tier: tiers.Tier) -> date:
    today = utcnow().date()
    return today - timedelta(days=today.weekday()) if tier.period == "week" else today


def _left(db: Session, user_id: str, tier: tiers.Tier) -> int | None:
    """Requests left in this period, without extras (below 0 if extras were used), or None for no limit."""
    if tier.limit is None:
        return None
    return tier.limit - _used(db, AIUsage.user_id == user_id, AIUsage.day >= _period_start(tier))


def _extra(db: Session, user_id: str) -> int:
    # Read from the database each time: a copy loaded earlier in the request may be out of date.
    return db.scalar(select(Account.extra_requests).where(Account.user_id == user_id)) or 0


def _refusal(db: Session, user_id: str, grace: int = 0) -> str | None:
    """Why this person's tier doesn't allow another request now, or None if it does."""
    name = _tier_name(db, user_id)
    tier = tiers.get(name)
    left = _left(db, user_id, tier)
    if left is not None and left + grace <= 0:
        if tier.period == "week":
            return f"You've used this week's {tier.limit} AI requests. They reset on Monday at midnight UTC."
        return f"You've used today's {tier.limit} AI requests. They reset at midnight UTC."
    if name == tiers.FREE:
        # All free accounts share a daily total, so signing up many times can't run up the bill.
        today = _used(db, AIUsage.day == utcnow().date(),
                      AIUsage.user_id.in_(select(Account.user_id).where(accounts.on_free_tier())))
        if today >= get_settings().ai_free_daily_total:
            return "Free AI requests have run out for everyone today. Please try again tomorrow."
    return None


def remaining(db: Session, user_id: str) -> int | None:
    """Requests left, with any extras; None when there is no limit."""
    left = _left(db, user_id, tiers.get(_tier_name(db, user_id)))
    return None if left is None else max(0, left) + _extra(db, user_id)


def allowance(db: Session, user_id: str) -> dict:
    """The limit and what's left of it, to show, and whether they can ask for more."""
    tier = tiers.get(_tier_name(db, user_id))
    asked_at, asking = db.execute(select(Account.asked_at, Account.asking).where(Account.user_id == user_id)).one()
    return {"limit": tier.limit, "period": tier.period, "remaining": remaining(db, user_id),
            "extra": _extra(db, user_id), "asking": asking, "can_ask": _can_ask(asked_at, asking)}


def _can_ask(asked_at: datetime | None, asking: bool) -> bool:
    """Once a week (from Monday, UTC), and not while a request is waiting for an answer."""
    monday = utcnow().date() - timedelta(days=utcnow().weekday())
    return not asking and (asked_at is None or asked_at.astimezone(timezone.utc).date() < monday)


def ask_for_more(db: Session, user_id: str) -> dict:
    """Put this person on the admin's list of people who want more AI requests."""
    now = allowance(db, user_id)
    if now["remaining"] != 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "You still have AI requests left")
    if now["asking"]:
        return now  # e.g. clicked twice
    if not now["can_ask"]:
        raise HTTPException(status.HTTP_409_CONFLICT, "You've already asked this week. You can ask again on Monday.")
    db.execute(update(Account).where(Account.user_id == user_id).values(asked_at=utcnow(), asking=True))
    db.commit()
    return allowance(db, user_id)


def sentences_allowed(db: Session, user_id: str) -> bool:
    """Whether Vocab may serve a question that Claude has to grade."""
    # Extras are for what someone chooses to ask, so they don't count here.
    return tiers.get(_tier_name(db, user_id)).sentences and _refusal(db, user_id) is None


def require(db: Session, user_id: str) -> None:
    """Refuse a new request once the limit and any extras are used up."""
    refusal = _refusal(db, user_id)
    if refusal and not _extra(db, user_id):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, refusal)


@dataclass(frozen=True)
class Reservation:
    day: date
    extra: bool  # paid for with an extra request


def _reserve(db: Session, user_id: str, grace: int) -> Reservation:
    """Count a request now, if the limit allows it."""
    # One at a time per person, so two requests can't both take the last one. The locks
    # are held only until the commit below, not while Claude replies.
    db.execute(select(Account.user_id).where(Account.user_id == user_id).with_for_update())
    if _tier_name(db, user_id) == tiers.FREE:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": FREE_LOCK})
    extra = False
    if refusal := _refusal(db, user_id):
        extra = _extra(db, user_id) > 0
        if not extra and (not grace or _refusal(db, user_id, grace)):
            db.rollback()
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, refusal)
    day = utcnow().date()
    db.execute(
        insert(AIUsage).values(user_id=user_id, day=day, requests=1)
        .on_conflict_do_update(index_elements=["user_id", "day"], set_={"requests": AIUsage.requests + 1})
    )
    if extra:
        _change_extra(db, user_id, -1)
    db.commit()
    return Reservation(day, extra)


def _change_extra(db: Session, user_id: str, by: int) -> None:
    db.execute(update(Account).where(Account.user_id == user_id).values(extra_requests=Account.extra_requests + by)
               .execution_options(synchronize_session=False))


def _settle(db: Session, user_id: str, reserved: Reservation, meter: Meter, give_back: bool) -> None:
    """Record what the request cost, or give it back if Claude was never reached."""
    changes = {name: getattr(AIUsage, name) + getattr(meter, name)
               for name in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
    if give_back and not meter.calls:
        changes = {"requests": AIUsage.requests - 1}
        if reserved.extra:
            _change_extra(db, user_id, 1)
    db.execute(update(AIUsage).where(AIUsage.user_id == user_id, AIUsage.day == reserved.day).values(changes)
               .execution_options(synchronize_session=False))
    db.commit()


@contextmanager
def metered(db: Session, user_id: str, grace: int = 0) -> Iterator[Meter]:
    """Run one student request: refuse it past the limit, count it, then record what it used."""
    reserved = _reserve(db, user_id, grace)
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
        _settle(db, user_id, reserved, meter, give_back)
        current_meter.reset(token)
