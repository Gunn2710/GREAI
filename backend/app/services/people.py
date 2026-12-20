"""What an admin can see and change about people (app/routers/admin.py).

Only accounts and AI totals: never anyone's chats, notes, sentences or answers.
"""
from datetime import date, datetime, time, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Account, AIUsage, utcnow
from app.services import accounts, tiers

PAGE = 100  # past this, the admin searches


def _out(db: Session, people: list[Account]) -> list[dict]:
    today = utcnow().date()

    def requests(since: date | None = None):
        total = func.sum(AIUsage.requests)
        return func.coalesce(total if since is None else total.filter(AIUsage.day >= since), 0)

    usage = {row[0]: row[1:] for row in db.execute(
        select(AIUsage.user_id, requests(today), requests(today - timedelta(days=29)), requests())
        .where(AIUsage.user_id.in_([p.user_id for p in people])).group_by(AIUsage.user_id))}
    out = []
    for p in people:
        used_today, used_month, used_ever = usage.get(p.user_id, (0, 0, 0))
        out.append({
            "user_id": p.user_id,
            "email": p.email,
            "role": "admin" if accounts.is_admin(p) else "student",
            "status": "active" if accounts.is_active(p) else "suspended",
            "tier": accounts.tier(p),
            "tier_until": accounts.tier_until(p),
            "joined": p.created_at.isoformat(),
            "last_seen": p.last_seen_at.isoformat() if p.last_seen_at else None,
            "ai_requests": {"today": used_today, "last_30_days": used_month, "total": used_ever},
            "extra_requests": p.extra_requests,
            "asked_at": p.asked_at.isoformat() if p.asking and p.asked_at else None,  # while it's unanswered
        })
    return out


def find(db: Session, search: str) -> dict:
    query = select(Account)
    if search:
        query = query.where(or_(Account.email.icontains(search, autoescape=True),
                                Account.user_id.icontains(search, autoescape=True)))
    shown = db.scalars(query.order_by(Account.asking.desc(), Account.last_seen_at.desc().nulls_last(), Account.user_id).limit(PAGE)).all()
    return {"people": _out(db, list(shown)),
            "total": db.scalar(select(func.count()).select_from(query.subquery()))}


def set_tier(db: Session, person: Account, tier: str, until: date | None) -> dict:
    """Give someone a tier, through the end of `until` (UTC) if it's set. Free means no grant."""
    ends = datetime.combine(until + timedelta(days=1), time(), timezone.utc) if until else None
    if ends and ends <= utcnow():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The end date has already passed")
    free = tier == tiers.FREE
    person.granted_tier = None if free else tier
    person.granted_until = None if free else ends
    db.commit()
    return _out(db, [person])[0]


def answer_request(db: Session, person: Account, extra: int) -> dict:
    """Give someone extra AI requests (0 declines), whether or not they asked."""
    person.extra_requests = Account.extra_requests + extra  # added in the database: they may be using one right now
    person.asking = False
    db.commit()
    db.refresh(person)
    return _out(db, [person])[0]


def waiting(db: Session) -> int:
    """How many people have asked for more and not had an answer."""
    return db.scalar(select(func.count()).select_from(Account).where(Account.asking))


def set_status(db: Session, person: Account, value: str, by: Account) -> dict:
    """Suspend someone, which stops the website and their agents at once, or let them back in."""
    if value == "suspended":
        if person.user_id == by.user_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't suspend yourself")
        if accounts.named_in_settings(person.user_id):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "This admin is set in GRE_ADMIN_USER_IDS, so they can't be suspended here")
    person.status = value
    db.commit()
    return _out(db, [person])[0]
