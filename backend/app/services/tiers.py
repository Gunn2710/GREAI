"""What each tier gets. The only difference is AI, because that's what costs money.

Which tier someone is on is worked out in services/accounts.py; the limits are
enforced in services/limits.py.
"""
from dataclasses import dataclass
from typing import Literal

from app.config import get_settings

FREE, PLUS, COMPLIMENTARY = "free", "plus", "complimentary"


@dataclass(frozen=True)
class Tier:
    limit: int | None             # Claude requests per period; None = no limit
    period: Literal["day", "week"] = "day"  # UTC; a week starts on Monday
    # Vocab may ask for a sentence, which Claude grades. Off where that would use up
    # the few requests there are without the student choosing to.
    sentences: bool = True


def get(name: str) -> Tier:
    if name == COMPLIMENTARY:
        limit = get_settings().ai_daily_limit
        return Tier(limit if limit > 0 else None)
    if name == PLUS:
        return Tier(30)
    return Tier(3, period="week", sentences=False)  # Free, and any name this code doesn't know
