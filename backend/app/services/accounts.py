"""Who may use the app and what they may do: each person's account, role and tier.

`app/auth.py` proves who someone is; this decides whether they're let in. An
account is created the first time someone signs in on the website.
"""
from datetime import timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, func, not_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Account, utcnow
from app.services.tiers import COMPLIMENTARY, FREE

SUSPENDED = "account_suspended"
SIGNUPS_PAUSED = "signups_paused"
ADMIN_ONLY = "admin_only"

DEV_ADMIN = "dev-user"  # the default user when there's no sign-in
SEEN_EVERY = timedelta(days=1)


def named_in_settings(user_id: str) -> bool:
    settings = get_settings()
    return user_id in settings.admin_user_ids or (settings.auth_mode == "dev" and user_id == DEV_ADMIN)


def is_admin(account: Account) -> bool:
    """GRE_ADMIN_USER_IDS wins over the database, so the owner can't be locked out."""
    return account.role == "admin" or named_in_settings(account.user_id)


def tier(account: Account) -> str:
    """Worked out each time, so a grant ends on its own."""
    if account.granted_tier and (account.granted_until is None or account.granted_until > utcnow()):
        return account.granted_tier
    return FREE


def tier_until(account: Account) -> str | None:
    """The last day (UTC) of the tier they were given, if it's running and has an end."""
    until = account.granted_until
    if tier(account) == FREE or until is None:
        return None
    # The database hands times back in its own time zone.
    return (until.astimezone(timezone.utc) - timedelta(days=1)).date().isoformat()


def on_free_tier() -> ColumnElement[bool]:
    """The same as tier(account) == FREE, for a query. Keep the two in step."""
    granted = (Account.granted_tier.is_not(None) & (Account.granted_tier != FREE)
               & (Account.granted_until.is_(None) | (Account.granted_until > utcnow())))
    return not_(func.coalesce(granted, False))


def is_active(account: Account) -> bool:
    return account.status == "active" or named_in_settings(account.user_id)


def require_active(account: Account) -> None:
    if not is_active(account):
        raise HTTPException(status.HTTP_403_FORBIDDEN, SUSPENDED)


def _first_tier(user_id: str) -> str | None:
    """What a new account is given: nothing (Free) once anyone can sign up, otherwise
    complimentary, because the owner let them in. Refused while sign-ups are paused."""
    settings = get_settings()
    if settings.auth_mode == "dev" or settings.signup == "invite":
        return COMPLIMENTARY
    if settings.signup == "paused" and not named_in_settings(user_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, SIGNUPS_PAUSED)
    return None


def sign_in(db: Session, user_id: str, email: str | None = None) -> Account:
    """The account behind a website request, created on the first one. Refused if suspended.

    `email` is kept only so an admin can tell who is who; it never grants anything.
    """
    account = db.get(Account, user_id)
    if account is None:
        # The page's first requests arrive together, so another one may have just created it.
        db.execute(insert(Account).values(user_id=user_id, granted_tier=_first_tier(user_id)).on_conflict_do_nothing())
        account = db.get_one(Account, user_id)
    require_active(account)
    now = utcnow()
    if email and account.email != email:
        account.email = email
    if account.last_seen_at is None or now - account.last_seen_at >= SEEN_EVERY:
        account.last_seen_at = now  # also saves a new account
    if db.dirty:
        db.commit()
    return account


def require_known(db: Session, user_id: str) -> None:
    """An agent may only read for someone who has already used the app, and isn't suspended."""
    account = db.get(Account, user_id)
    if account is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No account: sign in to the app first")
    require_active(account)
