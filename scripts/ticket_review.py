#!/usr/bin/env python3
"""The parts of QA & Security that don't involve Claude. Run by
.github/workflows/qa-ticket.yml on the builder's pull requests:

    start    saves the ticket and what the builder claimed
    report   posts the result, and sends the ticket back to the builder if it failed

The verdict is worked out here from the individual results, not by the agent. It
never approves the pull request: that's the owner's.
"""
import json
import os
import re
import sys
from pathlib import Path

from post_ticket_check import bullets, clean, comment, gh
from ticket_build import BASE, QA_MARK, api, conversation, current_plan, every, feedback_on, from_bot, output, schema, set_status

FAILED = "<!-- ticket-qa-failed -->"
MAX_ROUNDS = 2  # failures before the owner is asked, instead of the builder
CHECK = "QA & Security"


def set_check(sha: str, state: str, text: str) -> None:
    gh("api", "-X", "POST", f"repos/{os.environ['GH_REPO']}/statuses/{sha}", "-f", f"state={state}", "-f", f"context={CHECK}",
       "-f", f"description={text}", "-f", f"target_url={os.environ['RUN_URL']}", "--silent", check=False)


def start() -> None:
    number = os.environ["PULL"]
    pull = api(f"pulls/{number}")
    branch = re.fullmatch(r"agent/(\d+)-[a-z0-9-]+", pull["head"]["ref"])
    if (not branch or pull["state"] != "open" or pull["base"]["ref"] != BASE
            or (pull["head"]["repo"] or {}).get("full_name") != os.environ["GH_REPO"]):
        print("Not an open pull request from the builder.")
        output(go="false")
        return
    issue = branch[1]
    ticket, comments = api(f"issues/{issue}"), every(f"issues/{issue}/comments")
    Path("ticket.json").write_text(json.dumps({
        "number": int(issue), "title": ticket["title"], "body": ticket["body"], "conversation": conversation(comments),
        "approved_plan": current_plan(ticket, comments), "builder_claims": pull["body"],
        "earlier_feedback": feedback_on(number)}, indent=2))
    output(go="true", issue=issue, sha=pull["head"]["sha"], schema=schema("qa"))
    set_check(pull["head"]["sha"], "pending", "Testing")


def verdict(result: dict) -> tuple[str, list[str]]:
    """pass, fail, or owner (something only they can check), with what decided it."""
    failed = [c["criterion"] for c in result["criteria"] if c["result"] == "fail"]
    failed += [f["problem"] for f in result["findings"] if f["blocking"]]
    if failed or not result["criteria"]:
        return "fail", failed or ["No acceptance criterion was tested."]
    untested = [c["criterion"] for c in result["criteria"] if c["result"] == "untested"]
    return ("owner", untested) if untested else ("pass", [])


def failures_since_owner(pull: str) -> int:
    """How often it failed since the owner last said something on the pull request."""
    count = 0
    for c in every(f"issues/{pull}/comments"):
        if c["author_association"] == "OWNER":
            count = 0
        elif from_bot(c, FAILED):
            count += 1
    return count


def render(result: dict, outcome: str, next_step: str) -> str:
    title = {"pass": "QA & Security: passed", "fail": "QA & Security: failed", "owner": "QA & Security: passed, with something for you to check"}
    icon = {"pass": "Pass", "fail": "**Fail**", "untested": "**Not tested**"}
    blocking = [f for f in result["findings"] if f["blocking"]]
    minor = [f for f in result["findings"] if not f["blocking"]]

    def finding(f: dict) -> str:
        return f"- **{f['kind'].capitalize()}**, {clean(f['where'])}: {clean(f['problem'])}\n  Fix: {clean(f['fix'])}"

    parts = [f"{QA_MARK}{FAILED if outcome == 'fail' else ''}\n## {title[outcome]}", clean(result["summary"]), f"**Next:** {next_step}"]
    if blocking:
        parts.append("### Must fix\n\n" + "\n".join(map(finding, blocking)))
    parts.append("### Acceptance criteria\n\n" + "\n".join(
        f"- {icon[c['result']]}: {clean(c['criterion'])}\n  {clean(c['evidence'])}" for c in result["criteria"]))
    parts.append("### Security\n\n" + (bullets(result["security"]) or "- Nothing was reported as checked."))
    if minor:
        parts.append("### Minor, not blocking\n\n" + "\n".join(map(finding, minor)))
    return "\n\n".join(parts)


def report() -> None:
    pull, issue, sha = os.environ["PULL"], os.environ["ISSUE"], os.environ["SHA"]
    if api(f"pulls/{pull}")["head"]["sha"] != sha:
        print("The branch changed while this ran, so the result is out of date. The newer version gets its own run.")
        return
    result = json.loads(os.environ.get("RESULT") or "null")
    if not result:
        comment(pull, f"{QA_MARK}\nQA & Security didn't finish, so this is untested. [See the run]({os.environ['RUN_URL']}). "
                      "To try again: Actions → QA & Security → Run workflow.")
        set_check(sha, "error", "Didn't finish")
        return

    outcome, reasons = verdict(result)
    again = outcome == "fail" and failures_since_owner(pull) + 1 < MAX_ROUNDS
    if outcome == "pass":
        next_step = "review and merge it, or comment with changes and move the ticket back to Todo."
    elif outcome == "owner":
        next_step = f"check what it couldn't test, then review and merge: {'; '.join(clean(r) for r in reasons)}"
    elif again:
        next_step = "nothing for you yet. The builder is fixing this."
    else:
        next_step = ("over to you, because it failed again after a fix. Comment with what to do and move the ticket to Todo, "
                     "or close this pull request.")
    comment(pull, render(result, outcome, next_step))
    set_check(sha, "failure" if outcome == "fail" else "success",
              {"pass": "Passed", "owner": "Passed, with something to check by hand", "fail": f"{len(reasons)} to fix"}[outcome])
    if again:
        gh("workflow", "run", "build-ticket.yml", "-f", f"issue={issue}")
    else:
        set_status(issue, "In review")


if __name__ == "__main__":
    {"start": start, "report": report}[sys.argv[1]]()
