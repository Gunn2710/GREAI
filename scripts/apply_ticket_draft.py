#!/usr/bin/env python3
"""Acts on the ticket checker's latest result when the owner adds a label:

    use draft        replaces the ticket's title and description with the draft
    create tickets   opens the smaller tickets from a split, and closes this one

Run by .github/workflows/ticket-check.yml. Only text the owner could read in the
comment is used, and only if the ticket hasn't changed since. GitHub keeps the
old description under "edited" on the issue.
"""
import html
import json
import os
import re

from post_ticket_check import TICKET_END, TICKET_START, comment, gh, version_of

BOT = "github-actions[bot]"
TICKET = re.compile(
    re.escape(TICKET_START).replace(re.escape("{kind}"), "(draft|split)").replace(re.escape("{version}"), "([0-9a-f]{16})")
    + r"\s*\*\*Title:\*\* ([^\n]+)\n\s*(?:\*\*Risk:\*\* (low|medium|high)\n)?(.*?)" + re.escape(TICKET_END), re.DOTALL)
IMAGE = re.compile(r"!\[[^\]]*\]\([^)\s]+[^)]*\)|<img\b[^>]*>")
CREATED = "<!-- tickets-created -->"


def accepted(kind: str, title: str, body: str | None, comments: list[dict]) -> list[dict] | str:
    """The tickets in the checker's newest result, or why they can't be used. Anyone can
    comment on a public repository, so only the workflow's own comments count."""
    missing = ("The latest check has no draft to use." if kind == "draft" else "The latest check didn't suggest a split.")
    for c in reversed(comments):
        text = (c["body"] or "").replace("\r\n", "\n")
        if c["user"]["login"] != BOT:
            continue
        if kind == "split" and CREATED in text:
            return "The tickets from this split were already created."
        # The ticket checker's result, or an idea's, which may offer a ticket.
        if "**Risk: " in text or TICKET.search(text):
            found = [m for m in TICKET.finditer(text) if m[1] == kind]
            break
    else:
        found = []
    if not found:
        return f"{missing} Add the `check` label to check the ticket again."
    if any(m[2] != version_of(title, body) for m in found):
        return ("The ticket changed after this was written, so nothing was done. "
                "Add the `check` label to check the new version.")
    # Titles are plain text, so undo the escaping the comment needed.
    return [{"title": html.unescape(m[3]).replace("\u200b", "").strip(), "risk": m[4], "body": m[5].strip()} for m in found]


def kept_from(body: str) -> str:
    """The owner's notes and images, which the draft doesn't include."""
    body = re.sub(r"<!--.*?-->", "", body.replace("\r\n", "\n"), flags=re.DOTALL)
    before, _, notes = body.partition("### Notes\n")
    notes = notes.strip()
    parts = [] if notes == "_No response_" else [notes]
    parts += IMAGE.findall(before)
    return "\n\n".join(p for p in parts if p)


def use_draft(issue: str, ticket: dict, draft: dict) -> None:
    notes = kept_from(ticket["body"] or "") or "_No response_"
    gh("issue", "edit", issue, "--title", draft["title"], "--body-file", "-",
       input=f"{draft['body']}\n\n### Notes\n\n{notes}")


def create_tickets(issue: str, ticket: dict, tickets: list[dict]) -> None:
    """The checker wrote these to its own standard, so they're labeled without another check."""
    kept = kept_from(ticket["body"] or "")
    notes = f"Split from #{issue}." + (f"\n\n{kept}" if kept else "")
    urls = []
    try:
        for t in tickets:
            labels = f"{'needs work' if 'To decide:' in t['body'] else 'ready'},risk: {t['risk']}"
            made = gh("issue", "create", "--title", t["title"], "--label", labels, "--body-file", "-",
                      input=f"{t['body']}\n\n### Notes\n\n{notes}", capture_output=True)
            urls.append(made.stdout.strip())
    finally:
        # Said even if it stopped partway, so nothing is created twice.
        if urls:
            left = len(tickets) - len(urls)
            comment(issue, f"{CREATED}\nSplit into:\n" + "\n".join(f"- {u}" for u in urls)
                    + (f"\n\nSomething went wrong, so the last {left} still need copying by hand." if left else ""))
    gh("issue", "close", issue, "--reason", "not planned")
    # An idea's prototype has done its job. Nothing to delete after a split.
    repo = f"repos/{os.environ['GH_REPO']}/git"
    for found in json.loads(gh("api", f"{repo}/matching-refs/heads/idea/{issue}-", capture_output=True).stdout):
        gh("api", "-X", "DELETE", f"{repo}/{found['ref']}", "--silent", check=False)


def main() -> None:
    issue, repo, label = os.environ["ISSUE"], os.environ["GH_REPO"], os.environ["LABEL"]

    def get(path: str, *args: str):
        return json.loads(gh("api", f"repos/{repo}/issues/{issue}{path}", *args, capture_output=True).stdout)

    ticket = get("")
    comments = [c for page in get("/comments", "--paginate", "--slurp") for c in page]
    kind = {"use draft": "draft", "create tickets": "split"}[label]
    tickets = accepted(kind, ticket["title"], ticket["body"], comments)
    recheck = False
    try:
        if isinstance(tickets, str):
            comment(issue, tickets)
        elif kind == "draft":
            use_draft(issue, ticket, tickets[0])
            recheck = True
        else:
            create_tickets(issue, ticket, tickets)
    finally:
        gh("issue", "edit", issue, "--remove-label", label, check=False)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"recheck={'true' if recheck else 'false'}\n")


if __name__ == "__main__":
    main()
