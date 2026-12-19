#!/usr/bin/env python3
"""The parts of building a ticket that don't involve Claude. Run by
.github/workflows/build-ticket.yml:

    start     checks the ticket may be built, and saves it for the builder
    publish   checks the builder's changes, then commits and pushes them to the
              ticket's own branch and opens a pull request into dev

The builder itself has no access to push, so these checks can't be skipped.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from post_ticket_check import bullets, clean, comment, gh

BASE = "dev"
BOT = "github-actions[bot]"
# On the builder's comments, so a later build can tell them from other workflows'.
MARK = "<!-- ticket-build -->"
# What CLAUDE.md rates high risk. The builder only takes low and medium tickets.
HIGH_RISK = re.compile(
    r"^(\.github/|\.claude/|scripts/|CLAUDE\.md$|vercel\.json$|docker-compose|\.git|\.vercelignore$|\.dockerignore$"
    r"|backend/(migrations/|alembic\.ini$|requirements|constraints|\.python-version$)"
    r"|backend/app/(auth|config|secrets_config|db|models|mcp_server)\.py$"
    r"|frontend/(package|\.npmrc|nginx|vite\.config))"
    r"|(^|/)(Dockerfile|\.env(?!\.example$)|\.dockerignore$|node_modules/)")
SECRET = re.compile(r"sk-ant-|sk_(live|test)_\w|gh[pousr]_\w{20}|github_pat_|-----BEGIN [A-Z ]*PRIVATE KEY")


def api(path: str, *args: str):
    return json.loads(gh("api", f"repos/{os.environ['GH_REPO']}/{path}", *args, capture_output=True).stdout)


def every(path: str) -> list[dict]:
    return [item for page in api(path, "--paginate", "--slurp") for item in page]


def set_status(issue: str, status: str) -> None:
    # Statuses are a GitHub preview. A card in the wrong column shouldn't fail a build.
    gh("api", "-X", "PATCH", f"repos/{os.environ['GH_REPO']}/issues/{issue}", "-f", f"status={status}",
       "--silent", check=False)


def output(**values: str) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for key, value in values.items():
            out.write(f"{key}={value}\n")


def branch_for(number: str, title: str) -> str:
    """agent/42-phone-layout-practice: see "Branches" in DEVELOPMENT.md."""
    words = re.sub(r"[^a-z0-9]+", " ", title.lower()).split()
    slug = ""
    for word in words:
        if len(slug) + len(word) >= 40:
            break
        slug += f"-{word}"
    return f"agent/{number}{slug or '-ticket'}"


def not_buildable(ticket: dict) -> str | None:
    labels = {label["name"] for label in ticket["labels"]}
    if ticket["state"] != "open" or "pull_request" in ticket:
        return "it isn't an open ticket."
    if "idea" in labels:
        return "it's an idea. Ideas need a prototype first, and that agent doesn't exist yet."
    if "ready" not in labels or "needs work" in labels:
        return "the ticket check hasn't marked it `ready`."
    if "risk: high" in labels:
        return "it's high risk. The builder doesn't take those, because you approve a written plan first."
    if not labels & {"risk: low", "risk: medium"}:
        return "it has no risk label. Add the `check` label to get one."
    return None


def feedback_on(branch: str) -> tuple[str | None, list[dict]]:
    """The branch's open pull request, and what the owner said on it."""
    owner = os.environ["GH_REPO"].split("/")[0]
    pulls = api(f"pulls?state=open&head={owner}:{branch}")
    if not pulls:
        return None, []
    number = str(pulls[0]["number"])
    said = [{"text": c["body"], **({"file": c["path"], "line": c.get("line")} if "path" in c else {})}
            for kind in (f"issues/{number}/comments", f"pulls/{number}/reviews", f"pulls/{number}/comments")
            for c in every(kind) if c["author_association"] == "OWNER" and c["body"]]
    return number, said


def start() -> None:
    issue = os.environ["ISSUE"]
    ticket = api(f"issues/{issue}")
    problem = not_buildable(ticket)
    if problem:
        comment(issue, f"{MARK}\nNot building this: {problem} I moved it back to Backlog.")
        set_status(issue, "Backlog")
        output(go="false")
        return

    # A ticket keeps its branch, even if its title changes.
    existing = [r["ref"].removeprefix("refs/heads/") for r in api(f"git/matching-refs/heads/agent/{issue}-")]
    branch = existing[0] if existing else branch_for(issue, ticket["title"])
    _, feedback = feedback_on(branch) if existing else (None, [])
    conversation = [
        {"from": "owner" if c["author_association"] == "OWNER" else "you", "text": c["body"]}
        for c in every(f"issues/{issue}/comments")
        if c["author_association"] == "OWNER" or (c["user"]["login"] == BOT and MARK in (c["body"] or ""))]
    Path("ticket.json").write_text(json.dumps(
        {"number": int(issue), "title": ticket["title"], "body": ticket["body"], "conversation": conversation,
         "feedback": feedback}, indent=2))
    output(go="true", branch=branch, ref=branch if existing else BASE)
    set_status(issue, "In progress")
    comment(issue, f"{MARK}\nBuilding on `{branch}`. [Follow the run]({os.environ['RUN_URL']})")


def refused(changes: list[tuple[str, str]], patch: str) -> str | None:
    """Why the builder's changes can't be pushed. `changes` is (mode, path) per file."""
    if not changes:
        return "It finished without changing anything."
    risky = [path for _, path in changes if HIGH_RISK.search(path)]
    if risky:
        return ("It needs changes to high-risk files, which this ticket isn't approved for: "
                + ", ".join(f"`{p}`" for p in risky[:8]) + ".")
    if any(mode not in ("100644", "100755", "000000") for mode, _ in changes):
        return "It added a symbolic link or a submodule, which isn't allowed."
    if SECRET.search(patch):
        return "The changes contain something that looks like a key."
    return None


def describe(result: dict, issue: str) -> str:
    done = [f"- [{'x' if c['done'] else ' '}] {clean(c['criterion'])}\n  {clean(c['how'])}" for c in result["criteria"]]
    parts = [f"Ticket: #{issue}", clean(result["summary"]), "### Acceptance criteria\n\n" + "\n".join(done)]
    if result["checks"]:
        parts.append("### Checks run\n\n" + bullets(result["checks"]))
    if result["notes"]:
        parts.append("### Worth knowing\n\n" + bullets(result["notes"]))
    parts.append("To ask for changes, comment here, then move the ticket back to Todo. The builder continues on this branch.")
    return "\n\n".join(parts)


def git(*args: str, **kwargs) -> str:
    return subprocess.run(["git", *args], check=True, text=True, capture_output=True, **kwargs).stdout


def give_up(issue: str, why: str) -> None:
    comment(issue, f"{MARK}\n{why}\n\nNothing was pushed, and I moved the ticket back to Backlog. "
                   f"Answer in a comment or edit the ticket, then move it to Todo to try again. "
                   f"[See the run]({os.environ['RUN_URL']})")
    set_status(issue, "Backlog")


def publish() -> None:
    """Runs in a fresh checkout of the commit the builder started from."""
    issue, branch, patch = os.environ["ISSUE"], os.environ["BRANCH"], Path(os.environ["PATCH"])
    result = json.loads(os.environ.get("RESULT") or "null")
    if not result or not patch.exists():
        return give_up(issue, "The build didn't finish.")
    if result["status"] == "blocked":
        return give_up(issue, "I stopped before finishing, because I need something from you:\n\n"
                       + (bullets(result["notes"]) or clean(result["summary"])))
    if not re.fullmatch(rf"agent/{issue}-[a-z0-9-]+", branch):
        sys.exit(f"Refusing to push to {branch}")

    if patch.stat().st_size:
        git("apply", "--index", "--binary", str(patch))
    raw = git("diff", "--cached", "--raw", "-z", "--no-renames").split("\0")
    changes = [(meta.split()[1], path) for meta, path in zip(raw[::2], raw[1::2])]
    problem = refused(changes, patch.read_text(errors="replace"))
    if problem:
        return give_up(issue, problem)

    title = api(f"issues/{issue}")["title"]
    git("-c", f"user.name={BOT}", "-c", f"user.email=41898282+{BOT}@users.noreply.github.com",
        "commit", "--quiet", "-m", f"{title} (#{issue})")
    git("push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")

    text = describe(result, issue)
    pull, _ = feedback_on(branch)
    if pull:
        comment(pull, f"Updated after your comments.\n\n{text}")
    else:
        made = gh("pr", "create", "--base", BASE, "--head", branch, "--title", title, "--body-file", "-",
                  input=text, capture_output=True, check=False)
        pull = made.stdout.strip().rsplit("/", 1)[-1]
        if made.returncode:
            comment(issue, f"{MARK}\nBuilt and pushed to `{branch}`, but GitHub wouldn't let me open the pull request. "
                           "Turn on Settings → Actions → General → \"Allow GitHub Actions to create and approve pull "
                           f"requests\", and [open this one yourself](https://github.com/{os.environ['GH_REPO']}/compare/"
                           f"{BASE}...{branch}?expand=1).\n\n{text}")
            set_status(issue, "In review")
            sys.exit(made.stderr)
    # A push by a workflow doesn't start CI by itself.
    gh("workflow", "run", "ci.yml", "--ref", branch, check=False)
    comment(issue, f"{MARK}\nReady for review: #{pull}")
    set_status(issue, "In review")


if __name__ == "__main__":
    {"start": start, "publish": publish}[sys.argv[1]]()
