#!/usr/bin/env python3
"""Posts the ticket checker's result on an issue, as a comment and labels.

Run by .github/workflows/ticket-check.yml in a job without Claude, so the agent
that reads tickets never holds a token that can write. `--dry-run` prints the
comment instead.
"""
import json
import os
import subprocess
import sys

VERDICTS = {"ready": "Ready to build", "needs_work": "Needs work", "split": "Split it first"}
NEXT = {
    "ready": "Move it to Todo to approve it for building.",
    "needs_work": "Edit the ticket or answer in a comment, then add the `check` label to check it again.",
    "split": "Open the smaller tickets and close this one, or edit it and add the `check` label.",
}
BEFORE_BUILDING = {"high": " You approve a written plan before anyone builds it.", "medium": "", "low": ""}
# Labels this script owns: name -> (color, description).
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
    "idea": ("c5def5", "Try it with a throwaway prototype first"),
}


def clean(text: str) -> str:
    """Claude read text anyone may have written, so its words can't ping people, embed
    images or HTML, or break out of their line."""
    text = " ".join(str(text).split())[:600]
    return text.replace("<", "&lt;").replace("@", "@\u200b").replace("![", "[").replace("](", "] (")


def render(result: dict) -> str:
    verdict, risk = result["verdict"], result["risk"]
    parts = [
        f"### {VERDICTS[verdict]}",
        clean(result["summary"]),
        f"**Risk: {risk}.** {clean(result['risk_reason'])}{BEFORE_BUILDING[risk]}",
    ]
    if result["split"] and verdict == "split":
        parts.append("**Suggested tickets**\n" + "\n".join(
            f"{n}. **{clean(t['title'])}**: {clean(t['delivers'])}" for n, t in enumerate(result["split"], 1)))
    if result["questions"]:
        parts.append("**Questions**\n" + "\n".join(
            f"{n}. {clean(q)}" for n, q in enumerate(result["questions"], 1)))
    if result["criteria"]:
        lines = []
        for c in result["criteria"]:
            lines.append(f"- [ ] {clean(c['suggested'])}" + (f"\n  Replaces: {clean(c['current'])}" if c["current"] else ""))
        parts.append("**Suggested acceptance criteria**\n" + "\n".join(lines))
    parts.append(NEXT[verdict])
    return "\n\n".join(parts)


def gh(*args: str, check: bool = True, **kwargs) -> None:
    subprocess.run(["gh", *args], check=check, **kwargs)


def main() -> None:
    raw = os.environ.get("RESULT", "")
    result = json.loads(raw) if raw else None
    if result:
        body = render(result)
    else:
        body = f"The ticket check didn't finish. [See the run]({os.environ.get('RUN_URL', '')}), then add the `check` label to try again."
    if "sk-ant-" in body:
        sys.exit("The result contains something that looks like a key, so it was not posted.")
    if "--dry-run" in sys.argv:
        print(body)
        return

    # Before the comment, since it tells the owner to add the `check` label.
    for name, (color, description) in (LABELS | OWNER_LABELS).items():
        gh("label", "create", name, "--color", color, "--description", description, "--force")

    issue = os.environ["ISSUE"]
    gh("issue", "comment", issue, "--body-file", "-", input=body, text=True)
    # Removed even after a failure, so adding it again starts a new check.
    gh("issue", "edit", issue, "--remove-label", "check", check=False)
    if result:
        wanted = {"ready" if result["verdict"] == "ready" else "needs work", f"risk: {result['risk']}"}
        gh("issue", "edit", issue, "--add-label", ",".join(sorted(wanted)),
           "--remove-label", ",".join(sorted(set(LABELS) - wanted)))


if __name__ == "__main__":
    main()
