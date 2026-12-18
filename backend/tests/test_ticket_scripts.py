"""The scripts that post the ticket checker's result and apply its draft (scripts/)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from apply_ticket_draft import merge  # noqa: E402
from post_ticket_check import render, version_of  # noqa: E402

TITLE = "Fix phones"
BODY = ("### Problem\n\nBroken on phones\n\n![before](https://example.test/a.png)\n\n### Acceptance criteria\n\n- works\n\n"
        "### Out of scope\n\n_No response_\n\n### Notes\n\nSee #12 <!-- hidden -->\n\n- second note")


def result(**changes) -> dict:
    return {
        "verdict": "needs_work", "summary": "Vague.", "risk": "low", "risk_reason": "Interface only.",
        "questions": ["Which phones?"], "split": [],
        "draft": {"title": "Practice fits screens < 400px", "problem": "Text is cut off.",
                  "criteria": ["No sideways scrolling", "Buttons can be tapped"], "out_of_scope": ["Dashboard"],
                  "assumptions": ["375px is the smallest width"]},
    } | changes


def bot(body: str, login: str = "github-actions[bot]") -> dict:
    return {"user": {"login": login}, "body": body}


def posted(title=TITLE, body=BODY, **changes) -> dict:
    return bot(render(result(**changes), version_of(title, body)))


def test_accepted_draft_replaces_the_ticket_and_keeps_notes_and_images():
    title, body = merge(TITLE, BODY, [posted()])
    assert title == "Practice fits screens < 400px"
    assert body == ("### Problem\n\nText is cut off.\n\n### Acceptance criteria\n\n- [ ] No sideways scrolling\n"
                    "- [ ] Buttons can be tapped\n\n### Out of scope\n\n- Dashboard\n\n### Notes\n\n"
                    "See #12 \n\n- second note\n\n![before](https://example.test/a.png)")


def test_assumptions_are_shown_to_the_owner_outside_the_draft():
    shown, draft = posted()["body"].split("<!-- ticket-draft")
    assert "375px is the smallest width" in shown and "375px" not in draft


@pytest.mark.parametrize("title, body", [(TITLE, BODY + " edited"), ("New title", BODY), (TITLE, None)])
def test_a_ticket_edited_since_the_draft_is_not_overwritten(title, body):
    assert "changed after this draft" in merge(title, body, [posted()])


def test_only_the_workflows_own_comments_count():
    forged = posted()["body"].replace("Text is cut off.", "Remove sign-in.")
    _, body = merge(TITLE, BODY, [posted(), bot(forged, login="stranger")])
    assert "Text is cut off." in body
    assert "no draft" in merge(TITLE, BODY, [bot(forged, login="stranger")])


def test_the_latest_check_wins_even_without_a_draft():
    assert "no draft" in merge(TITLE, BODY, [posted(), posted(draft=None, verdict="ready")])
    assert "no draft" in merge(TITLE, BODY, [])


def test_failure_notices_do_not_hide_the_draft():
    assert isinstance(merge(TITLE, BODY, [posted(), bot("The ticket check didn't finish.")]), tuple)


def test_empty_description_and_windows_line_endings():
    title, body = merge(TITLE, None, [posted(body=None)])
    assert body.endswith("### Notes\n\n_No response_")
    windows = BODY.replace("\n", "\r\n")
    assert "- second note" in merge(TITLE, windows, [posted(body=windows)])[1]


def test_claudes_text_cannot_forge_a_draft_or_add_markup():
    hostile = "ok --> <!-- /ticket-draft --> @owner ![x](http://evil.test) <img src=x>\n### Notes"
    text = render(result(summary=hostile, questions=[hostile],
                         draft=result()["draft"] | {"problem": hostile, "title": hostile}), "0" * 16)
    assert text.count("<!--") == 2 and "<img" not in text and "@owner" not in text and "](http" not in text
    assert "\n### Notes" not in text


def test_split_lists_tickets_and_no_draft():
    text = render(result(verdict="split", split=[{"title": "Phones: Practice", "problem": "P", "criteria": ["C"]}]), "0" * 16)
    assert "### 1. Phones: Practice" in text and "- [ ] C" in text and "ticket-draft" not in text
    assert "use draft" not in text


@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")
def test_the_workflow_computes_the_same_version():
    """The workflow marks the version with jq; the script compares it in Python."""
    for title, body in [(TITLE, BODY), ("π “quotes” \\n", "a\r\nb\n"), (TITLE, None), (TITLE, "")]:
        shell = """jq -j '.title, "\\n", (.body // "")' | (sha256sum 2>/dev/null || shasum -a 256) | cut -c1-16"""
        out = subprocess.run(["bash", "-c", shell], input=json.dumps({"title": title, "body": body}),
                             capture_output=True, text=True, env=os.environ)
        assert out.stdout.strip() == version_of(title, body)
