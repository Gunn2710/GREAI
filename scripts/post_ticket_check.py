#!/usr/bin/env python3
"""Posts the ticket checker's result on an issue, as a comment and labels.

Run by .github/workflows/ticket-check.yml in a job without Claude, so the agent
that reads tickets never holds a token that can write. `--dry-run` prints the
comment instead. apply_ticket_draft.py reads the draft back out of the comment.
"""
import hashlib
import json
import os
import subprocess
import sys

VERDICTS = {"ready": "Ready to build", "needs_work": "Needs work", "split": "Split it first"}
BEFORE_BUILDING = {"high": " You approve a written plan before anyone builds it.", "medium": "", "low": ""}
# Labels this script sets: name -> (color, description).
LABELS = {
    "ready": ("0e8a16", "Checked: clear enough to build"),
    "needs work": ("d93f0b", "Checked: has gaps or is too big"),
    "risk: low": ("ededed", "Interface, wording, docs or tests"),
    "risk: medium": ("fbca04", "Scheduling, scoring, API or content"),
    "risk: high": ("b60205", "Sign-in, data, dependencies or CI: needs an approved plan"),
}
# Labels the owner adds by hand. Created here too, so there's nothing to set up.
OWNER_LABELS = {
    "check": ("1d76db", "Check this ticket again"),
    "use draft": ("1d76db", "Replace this ticket with the checker's latest draft"),
    "create tickets": ("1d76db", "Open the checker's smaller tickets and close this one"),
    "idea": ("c5def5", "Try it with a throwaway prototype first"),
}
# Around each ticket in the comment. What's between them is what the owner sees and approves.
TICKET_START = "<!-- ticket-{kind} for:{version} -->"
TICKET_END = "<!-- /ticket -->"


def version_of(title: str, body: str | None) -> str:
    """Identifies a ticket's exact text, so a draft can't overwrite later edits."""
    return hashlib.sha256(f"{title}\n{body or ''}".encode()).hexdigest()[:16]


def clean(text: str) -> str:
    """Claude read text anyone may have written, so its words can't ping people, embed
    images or HTML, or break out of their line."""
    text = " ".join(str(text).split())[:2000]
    return text.replace("<", "&lt;").replace("@", "@\u200b").replace("![", "[").replace("](", "] (")


def bullets(items: list[str], mark: str = "-") -> str:
    return "\n".join(f"{mark} {clean(i)}" for i in items)


def numbered(items: list[str]) -> str:
    return "\n".join(f"{n}. {clean(i)}" for n, i in enumerate(items, 1))


def render_ticket(ticket: dict, kind: str, version: str) -> str:
    """A ticket the owner can accept, with the same headings as the ticket form."""
    return "\n\n".join([
        TICKET_START.format(kind=kind, version=version),
        f"**Title:** {clean(ticket['title'])}",
        *([f"**Risk:** {ticket['risk']}"] if kind == "split" else []),
        f"### Problem\n\n{clean(ticket['problem'])}",
        f"### Acceptance criteria\n\n{bullets(ticket['criteria'], '- [ ]')}",
        f"### Out of scope\n\n{bullets(ticket['out_of_scope']) or '_No response_'}",
        TICKET_END,
    ])


def next_step(verdict: str, has_draft: bool) -> str:
    if verdict == "split":
        return ("If the tickets below are right, add the `create tickets` label to open them and close this one. "
                "To change them, say what in a comment.")
    if not has_draft:
        return ("Move it to Todo to approve it for building." if verdict == "ready" else
                "Answer in a comment, or edit the ticket and add the `check` label.")
    use = ("add the `use draft` label to replace the title and description with the draft below. "
           "Your notes and images are kept, and the ticket is checked again.")
    if verdict == "ready":
        return f"Move it to Todo to approve it as it is. Or {use}"
    return f"To change the draft, answer in a comment. If it's right, {use}"


def render(result: dict, version: str) -> str:
    verdict, risk = result["verdict"], result["risk"]
    draft = result["draft"] if verdict != "split" else None
    parts = [
        f"### {VERDICTS[verdict]}",
        clean(result["summary"]),
        f"**Risk: {risk}.** {clean(result['risk_reason'])}{BEFORE_BUILDING[risk]}",
    ]
    if result["questions"]:
        parts.append("**Questions**\n" + numbered(result["questions"]))
    parts.append(f"**Next:** {next_step(verdict, bool(draft))}")
    if draft or verdict == "split":
        parts += ["---", "## Draft" if draft else "## Suggested tickets"]
        if result["assumptions"]:
            parts.append("**Check these. You didn't say them, so I assumed:**\n" + bullets(result["assumptions"]))
    if draft:
        parts.append(render_ticket(draft, "draft", version))
    if verdict == "split":
        for n, ticket in enumerate(result["split"], 1):
            parts += [f"## {n} of {len(result['split'])}", render_ticket(ticket, "split", version)]
    return "\n\n".join(parts)


def gh(*args: str, check: bool = True, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], check=check, text=True, **kwargs)


def comment(issue: str, body: str) -> None:
    gh("issue", "comment", issue, "--body-file", "-", input=body)


def main() -> None:
    raw = os.environ.get("RESULT", "")
    result = json.loads(raw) if raw else None
    if result:
        body = render(result, os.environ.get("VERSION", ""))
    else:
        body = (f"The ticket check didn't finish. [See the run]({os.environ.get('RUN_URL', '')}), "
                "then add the `check` label to try again.")
    if "sk-ant-" in body:
        sys.exit("The result contains something that looks like a key, so it was not posted.")
    if "--dry-run" in sys.argv:
        print(body)
        return

    # Before the comment, since it tells the owner which label to add.
    for name, (color, description) in (LABELS | OWNER_LABELS).items():
        gh("label", "create", name, "--color", color, "--description", description, "--force")

    issue = os.environ["ISSUE"]
    comment(issue, body)
    # Removed even after a failure, so adding it again starts a new check.
    gh("issue", "edit", issue, "--remove-label", "check", check=False)
    if result:
        wanted = {"ready" if result["verdict"] == "ready" else "needs work", f"risk: {result['risk']}"}
        gh("issue", "edit", issue, "--add-label", ",".join(sorted(wanted)),
           "--remove-label", ",".join(sorted(set(LABELS) - wanted)))


if __name__ == "__main__":
    main()
