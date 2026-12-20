"""Admin routes: who uses the app, their tier, and whether they may use it.

They show how much AI someone used, never what they wrote or answered. Every
route needs an admin (see require_admin in app/auth.py), set here on the router.
"""
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.db import get_db
from app.models import Account
from app.services import people

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


def _person_or_404(user_id: str, db: Session = Depends(get_db)) -> Account:
    account = db.get(Account, user_id)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such person")
    return account


@router.get("/people")
def list_people(search: str = Query(default="", max_length=200), db: Session = Depends(get_db)):
    """Everyone with an account: those asking for more AI first, then most recently seen."""
    return people.find(db, search.strip())


class TierIn(BaseModel):
    tier: Literal["free", "plus", "complimentary"]
    until: date | None = Field(default=None, le=date(2100, 1, 1))  # the last day of it (UTC); None = no end


@router.put("/people/{user_id}/tier")
def set_tier(body: TierIn, person: Account = Depends(_person_or_404), db: Session = Depends(get_db)):
    return people.set_tier(db, person, body.tier, body.until)


class ExtraIn(BaseModel):
    requests: int = Field(ge=0, le=500)  # 0 = decline


@router.post("/people/{user_id}/extra")
def give_extra(body: ExtraIn, person: Account = Depends(_person_or_404), db: Session = Depends(get_db)):
    return people.answer_request(db, person, body.requests)


class StatusIn(BaseModel):
    status: Literal["active", "suspended"]


@router.put("/people/{user_id}/status")
def set_status(body: StatusIn, person: Account = Depends(_person_or_404),
               admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    return people.set_status(db, person, body.status, by=admin)
