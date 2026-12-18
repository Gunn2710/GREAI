#!/usr/bin/env python3
"""Replaces a ticket's title and description with the checker's latest draft.

Run by .github/workflows/ticket-check.yml when the owner adds the `use draft`
label. GitHub keeps the old text under "edited" on the issue.
"""
import html
import json
import os
import re

from post_ticket_check import DRAFT_END, DRAFT_START, comment, gh, version_of

BOT = "github-actions[bot]"
DRAFT = re.compile(
    re.escape(DRAFT_START).replace(re.escape("{version}"), "([0-9a-f]{16})")
    + r"\s*\*\*Title:\*\* ([^\n]+)\n(.*?)" + re.escape(DRAFT_END), re.DOTALL)
IMAGE = re.compile(r"!\[[^\]]*\]\([^)\s]+[^)]*\)|<img\b[^>]*>")


def latest_draft(comments: list[dict]) -> tuple[str, str, str] | None:
    """(version, title, description) from the checker's newest result. Anyone can comment
    on a public repository, so only the workflow's own comments count."""
    for c in reversed(comments):
        text = (c["body"] or "").replace("\r\n", "\n")
        if c["user"]["login"] == BOT and "**Risk: " in text:
            found = DRAFT.search(text)
            return (found[1], found[2], found[3].strip()) if found else None
    return None


def kept_from(body: str) -> str:
    """The owner's notes and images, which the draft doesn't include."""
    body = re.sub(r"<!--.*?-->", "", body.replace("\r\n", "\n"), flags=re.DOTALL)
    before, _, notes = body.partition("### Notes\n")
    notes = notes.strip()
    parts = [] if notes == "_No response_" else [notes]
    parts += IMAGE.findall(before)
    return "\n\n".join(p for p in parts if p)


def merge(title: str, body: str | None, comments: list[dict]) -> tuple[str, str] | str:
    """The new title and description, or why the draft can't be used."""
    draft = latest_draft(comments)
    if draft is None:
        return "The latest check has no draft to use. Add the `check` label to get a new one."
    version, new_title, description = draft
    if version != version_of(title, body):
        return ("The ticket changed after this draft was written, so nothing was replaced. "
                "Add the `check` label to get a draft of the new version.")
    notes = kept_from(body or "")
    # Titles are plain text, so undo the escaping the comment needed.
    plain = html.unescape(new_title).replace("\u200b", "").strip()
    return plain, f"{description}\n\n### Notes\n\n{notes or '_No response_'}"


def main() -> None:
    issue, repo = os.environ["ISSUE"], os.environ["GH_REPO"]

    def get(path: str, *args: str):
        return json.loads(gh("api", f"repos/{repo}/issues/{issue}{path}", *args, capture_output=True).stdout)

    ticket = get("")
    comments = [c for page in get("/comments", "--paginate", "--slurp") for c in page]
    result = merge(ticket["title"], ticket["body"], comments)
    applied = not isinstance(result, str)
    if applied:
        gh("issue", "edit", issue, "--title", result[0], "--body-file", "-", input=result[1])
    else:
        comment(issue, result)
    gh("issue", "edit", issue, "--remove-label", "use draft", check=False)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"applied={'true' if applied else 'false'}\n")


if __name__ == "__main__":
    main()
