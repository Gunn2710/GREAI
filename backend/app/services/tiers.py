"""What each tier gets. The only difference is AI, because that's what costs money.

Which tier someone is on is worked out in services/accounts.py; the limits are
enforced in services/limits.py.
"""
from dataclasses import dataclass

from app.config import get_settings

FREE, PLUS, COMPLIMENTARY = "free", "plus", "complimentary"


@dataclass(frozen=True)
class Tier:
    per_day: int | None = None   # Claude requests a day (UTC); None = no daily limit
    in_total: int | None = None  # Claude requests ever; None = no overall limit
    # Vocab may ask for a sentence, which Claude grades. Off where that would use up
    # the few requests there are without the student choosing to.
    sentences: bool = True


def get(name: str) -> Tier:
    if name == COMPLIMENTARY:
        limit = get_settings().ai_daily_limit
        return Tier(per_day=limit if limit > 0 else None)
    if name == PLUS:
        return Tier(per_day=30)
    return Tier(in_total=3, sentences=False)  # Free, and any name this code doesn't know
