"""The backend with sample data, for trying the interface without signing in.

    cd backend && .venv/bin/python scripts/demo_server.py      # http://localhost:8001

It uses a throwaway database that's gone when it stops, or an empty one given in
GRE_DEMO_DATABASE_URL. It ignores .env, so it can't reach Supabase or Claude.
"""
import os
import random
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get("GRE_DEMO_DATABASE_URL")
if not url:
    import pgserver

    _pg = pgserver.get_server(tempfile.mkdtemp(), cleanup_mode="stop")
    url = _pg.get_uri()
os.environ |= {"GRE_DATABASE_URL": url, "GRE_ENV_FILE": "", "GRE_AUTH_MODE": "dev", "GRE_AI_ENABLED": "false"}

import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Attempt, utcnow  # noqa: E402

USER = "dev-user"
PORT = int(os.environ.get("PORT", "8001"))


def study(client: TestClient, rng: random.Random, answers: int) -> None:
    """Answers questions through the API, some of them wrong, so every page has something to show."""
    for _ in range(answers):
        item = client.get("/api/study/next", params={"format": "mcq", "focus": "new"}).json().get("item")
        if item is None:
            return
        options = range(len(item["payload"].get("options") or []))
        if item["item_type"] == "synonyms":
            response = {"selected": rng.sample(options, 2)}
        else:
            response = {"selected": rng.choice(options)} if options else {"known": True, "rating": 3}
        client.post(f"/api/study/items/{item['id']}/answer",
                    json={"response": response, "response_ms": rng.randint(1500, 9000), "confidence": "sure"})


def spread_over_weeks(rng: random.Random) -> None:
    """Copies today's answers onto earlier days, for the streak and the check-in grid."""
    with SessionLocal() as db:
        today = db.scalars(select(Attempt).where(Attempt.user_id == USER, Attempt.word_id.is_not(None))).all()
        for day in range(1, 90):
            if day > 6 and rng.random() < 0.35:
                continue
            for a in rng.sample(today, rng.randint(1, len(today))):
                db.add(Attempt(user_id=USER, item_id=a.item_id, section=a.section, item_type=a.item_type,
                               word_id=a.word_id, correct=rng.random() < 0.8,
                               created_at=utcnow() - timedelta(days=day)))
        db.commit()


if __name__ == "__main__":
    rng = random.Random(7)
    with TestClient(app) as client:
        if not client.get("/api/stats").json()["reviews_today"]:
            client.put("/api/me/profile", json={
                "test_date": (utcnow() + timedelta(days=75)).date().isoformat(),
                "target_verbal": 162, "target_quant": 166, "daily_new_words": 30})
            study(client, rng, answers=45)
            spread_over_weeks(rng)
    print(f"Demo data ready: http://localhost:{PORT}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
