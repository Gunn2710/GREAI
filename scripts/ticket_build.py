#!/usr/bin/env python3
"""The parts of working on a ticket that don't involve Claude. Run by
.github/workflows/build-ticket.yml:

    start     decides what the ticket needs, and saves it for the agent
    publish   checks what the agent made, then posts or pushes it

What a ticket needs, when the owner moves it to Todo:

    build   low or medium risk, or high risk with an approved plan: changes on the
            ticket's own branch, and a pull request into dev
    plan    high risk: a written plan for the owner to approve
    idea    labeled `idea`: a prototype on an idea/ branch that is never merged

The agents have no access to push, so these checks can't be skipped.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from post_ticket_check import bullets, clean, comment, gh, render_ticket, version_of

BASE = "dev"
BOT = "github-actions[bot]"
SCHEMAS = Path(__file__).parent / "schemas"
AGENTS = {"build": "ticket-builder", "plan": "ticket-planner", "idea": "idea-prototyper"}
APPROVED = "plan approved"

# On these agents' comments, so a later run can tell them from other workflows'.
MARK = "<!-- ticket-build -->"
PLAN_MARK = "<!-- ticket-plan for:{version} -->"
QA_MARK = "<!-- ticket-qa -->"

# The agents' own rules and checks. Nothing an agent makes may change these, plan or not.
PROTECTED = re.compile(
    r"^(\.github/|\.claude/|scripts/|CLAUDE\.md$|\.git)|(^|/)(\.env(?!\.example$)|node_modules/|\.venv/)")
# The rest of what CLAUDE.md rates high risk: only with a plan that names the file.
HIGH_RISK = re.compile(
    r"^(vercel\.json$|docker-compose|\.vercelignore$"
    r"|backend/(migrations/|alembic\.ini$|requirements|constraints|\.python-version$)"
    r"|backend/app/(auth|config|secrets_config|db|models|mcp_server)\.py$"
    r"|frontend/(package|\.npmrc|nginx|vite\.config))"
    r"|(^|/)(Dockerfile|\.dockerignore$)")
SECRET = re.compile(r"sk-ant-|sk_(live|test)_\w|gh[pousr]_\w{20}|github_pat_|-----BEGIN [A-Z ]*PRIVATE KEY")


# --- GitHub -----------------------------------------------------------------------

def api(path: str, *args: str):
    return json.loads(gh("api", f"repos/{os.environ['GH_REPO']}/{path}", *args, capture_output=True).stdout)


def every(path: str) -> list[dict]:
    return [item for page in api(path, "--paginate", "--slurp") for item in page]


def set_status(issue: str, status: str) -> None:
    # Statuses are a GitHub preview. A card in the wrong column shouldn't fail a run.
    gh("api", "-X", "PATCH", f"repos/{os.environ['GH_REPO']}/issues/{issue}", "-f", f"status={status}",
       "--silent", check=False)


def output(**values: str) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for key, value in values.items():
            out.write(f"{key}={value}\n")


def schema(name: str) -> str:
    return json.dumps(json.loads((SCHEMAS / f"{name}.json").read_text()), separators=(",", ":"))


def labels_of(ticket: dict) -> set[str]:
    return {label["name"] for label in ticket["labels"]}


def from_bot(c: dict, mark: str) -> bool:
    """Anyone can comment on a public repository, so a marker alone proves nothing."""
    return c["user"]["login"] == BOT and mark in (c["body"] or "")


def conversation(comments: list[dict]) -> list[dict]:
    """The owner's comments and these agents' own. Nobody else's."""
    return [{"from": "owner" if c["author_association"] == "OWNER" else "you", "text": c["body"]}
            for c in comments
            if c["author_association"] == "OWNER" or from_bot(c, MARK) or from_bot(c, "<!-- ticket-plan ")]


# --- start ------------------------------------------------------------------------

def branch_for(number: str, title: str, kind: str = "agent") -> str:
    """agent/42-phone-layout-practice: see "Branches" in DEVELOPMENT.md."""
    slug = ""
    for word in re.sub(r"[^a-z0-9]+", " ", title.lower()).split():
        if len(slug) + len(word) >= 40:
            break
        slug += f"-{word}"
    return f"{kind}/{number}{slug or '-ticket'}"


def current_plan(ticket: dict, comments: list[dict]) -> str | None:
    """The newest plan, unless the ticket changed after it was written."""
    plans = [c["body"] for c in comments if from_bot(c, "<!-- ticket-plan ")]
    mark = PLAN_MARK.format(version=version_of(ticket["title"], ticket["body"]))
    return plans[-1] if plans and mark in plans[-1] else None


def needs(ticket: dict, comments: list[dict]) -> tuple[str | None, str]:
    """What to do for a ticket, or None and the reason it can't go ahead."""
    labels = labels_of(ticket)
    if ticket["state"] != "open" or "pull_request" in ticket:
        return None, "it isn't an open ticket."
    if "idea" in labels:
        return "idea", ""
    if "ready" not in labels or "needs work" in labels:
        return None, "the ticket check hasn't marked it `ready`."
    if "risk: high" in labels:
        return ("build" if APPROVED in labels and current_plan(ticket, comments) else "plan"), ""
    if not labels & {"risk: low", "risk: medium"}:
        return None, "it has no risk label. Add the `check` label to get one."
    return "build", ""


def pull_for(branch: str) -> str | None:
    owner = os.environ["GH_REPO"].split("/")[0]
    pulls = api(f"pulls?state=open&head={owner}:{branch}")
    return str(pulls[0]["number"]) if pulls else None


def feedback_on(pull: str) -> list[dict]:
    """What the owner and QA & Security said on a pull request, oldest first."""
    said = []
    for kind in (f"issues/{pull}/comments", f"pulls/{pull}/reviews", f"pulls/{pull}/comments"):
        for c in every(kind):
            who = "owner" if c["author_association"] == "OWNER" else "qa" if from_bot(c, QA_MARK) else None
            if who and c["body"]:
                place = {"file": c["path"], "line": c.get("line")} if "path" in c else {}
                said.append((c.get("created_at") or c.get("submitted_at") or "", {"from": who, "text": c["body"], **place}))
    return [item for _, item in sorted(said, key=lambda s: s[0])]


def start() -> None:
    issue = os.environ["ISSUE"]
    ticket, comments = api(f"issues/{issue}"), every(f"issues/{issue}/comments")
    mode, problem = needs(ticket, comments)
    if mode is None:
        comment(issue, f"{MARK}\nNot starting this: {problem} I moved it back to Backlog.")
        set_status(issue, "Backlog")
        output(go="false")
        return

    branch, ref, feedback = "", BASE, []
    if mode != "plan":
        # A ticket keeps its branch, even if its title changes.
        kind = "idea" if mode == "idea" else "agent"
        existing = [r["ref"].removeprefix("refs/heads/") for r in api(f"git/matching-refs/heads/{kind}/{issue}-")]
        branch = existing[0] if existing else branch_for(issue, ticket["title"], kind)
        if existing:
            ref, pull = branch, pull_for(branch)
            feedback = feedback_on(pull) if pull else []
    elif APPROVED in labels_of(ticket):
        # The approval was for an older version of the ticket.
        gh("issue", "edit", issue, "--remove-label", APPROVED, check=False)

    Path("ticket.json").write_text(json.dumps({
        "number": int(issue), "title": ticket["title"], "body": ticket["body"], "conversation": conversation(comments),
        "approved_plan": current_plan(ticket, comments) if mode == "build" and "risk: high" in labels_of(ticket) else None,
        "feedback": feedback}, indent=2))
    output(go="true", mode=mode, agent=AGENTS[mode], schema=schema(mode), branch=branch, ref=ref)
    set_status(issue, "In progress")
    doing = {"build": f"Building on `{branch}`.", "idea": f"Trying this out on `{branch}`.",
             "plan": "This is high risk, so I'm writing a plan for you to approve first."}[mode]
    comment(issue, f"{MARK}\n{doing} [Follow the run]({os.environ['RUN_URL']})")


# --- publish ----------------------------------------------------------------------

def planned_files(plan: str | None) -> list[str]:
    """The files an approved plan names. The owner read this same list."""
    section = (plan or "").partition("### High-risk files\n")[2].partition("\n###")[0]
    return re.findall(r"^- `([^`\n]+)`", section, re.MULTILINE)


def covered(path: str, allowed: list[str]) -> bool:
    return any(path == a or (a.endswith("/") and path.startswith(a)) for a in allowed)


def refused(changes: list[tuple[str, str]], patch: str, mode: str = "build", allowed: list[str] = []) -> str | None:
    """Why an agent's changes can't be pushed. `changes` is (mode, path) per file."""
    def listed(paths: list[str]) -> str:
        return ", ".join(f"`{p}`" for p in paths[:8])

    if not changes:
        return "It finished without changing anything."
    protected = [path for _, path in changes if PROTECTED.search(path)]
    if protected:
        return f"It changed files agents may never touch: {listed(protected)}. Changes there are yours to make by hand."
    # A prototype is never merged or deployed, so it may try things a build can't.
    risky = [path for _, path in changes if HIGH_RISK.search(path) and not covered(path, allowed)] if mode == "build" else []
    if risky:
        return (f"It needs changes to high-risk files that {'the plan does not name' if allowed else 'this ticket is not approved for'}: "
                f"{listed(risky)}. If that's right, change its risk label to `risk: high` to get a plan.")
    if any(kind not in ("100644", "100755", "000000") for kind, _ in changes):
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


def push(issue: str, branch: str, mode: str, title: str, allowed: list[str]) -> str | None:
    """Commits the patch in this fresh checkout and pushes it. Returns why not, if it can't."""
    patch = Path(os.environ["PATCH"])
    if not re.fullmatch(rf"{'idea' if mode == 'idea' else 'agent'}/{issue}-[a-z0-9-]+", branch):
        sys.exit(f"Refusing to push to {branch}")
    if patch.stat().st_size:
        git("apply", "--index", "--binary", str(patch))
    raw = git("diff", "--cached", "--raw", "-z", "--no-renames").split("\0")
    changes = [(meta.split()[1], path) for meta, path in zip(raw[::2], raw[1::2])]
    problem = refused(changes, patch.read_text(errors="replace"), mode, allowed)
    if problem:
        return problem
    git("-c", f"user.name={BOT}", "-c", f"user.email=41898282+{BOT}@users.noreply.github.com",
        "commit", "--quiet", "-m", f"{'Prototype: ' if mode == 'idea' else ''}{title} (#{issue})")
    git("push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
    return None


def publish_build(issue: str, ticket: dict, result: dict) -> None:
    branch, comments = os.environ["BRANCH"], every(f"issues/{issue}/comments")
    high = "risk: high" in labels_of(ticket)
    allowed = planned_files(current_plan(ticket, comments)) if high and APPROVED in labels_of(ticket) else []
    problem = push(issue, branch, "build", ticket["title"], allowed)
    if problem:
        return give_up(issue, problem)

    text, pull = describe(result, issue), pull_for(branch)
    if pull:
        comment(pull, f"Updated.\n\n{text}")
    else:
        made = gh("pr", "create", "--base", BASE, "--head", branch, "--title", ticket["title"], "--body-file", "-",
                  input=text, capture_output=True, check=False)
        pull = made.stdout.strip().rsplit("/", 1)[-1]
        if made.returncode:
            comment(issue, f"{MARK}\nBuilt and pushed to `{branch}`, but GitHub wouldn't let me open the pull request. "
                           "Turn on Settings → Actions → General → \"Allow GitHub Actions to create and approve pull "
                           f"requests\", and [open this one yourself](https://github.com/{os.environ['GH_REPO']}/compare/"
                           f"{BASE}...{branch}?expand=1).\n\n{text}")
            set_status(issue, "In review")
            sys.exit(made.stderr)
    # What a workflow does starts no other workflow, except when asked like this.
    gh("workflow", "run", "ci.yml", "--ref", branch, check=False)
    gh("workflow", "run", "qa-ticket.yml", "-f", f"pull={pull}", check=False)
    comment(issue, f"{MARK}\nBuilt: #{pull}. QA & Security is testing it now.")
    set_status(issue, "In review")


def publish_plan(issue: str, ticket: dict, result: dict) -> None:
    files = [f for f in result["files"] if re.fullmatch(r"[\w./\[\]-]+", f["path"]) and ".." not in f["path"]]
    by_hand = [f["path"] for f in files if PROTECTED.search(f["path"])]
    files = [f for f in files if f["path"] not in by_hand]
    parts = [f"{PLAN_MARK.format(version=version_of(ticket['title'], ticket['body']))}\n## Plan", clean(result["summary"]),
             "### Steps\n\n" + "\n".join(f"{n}. {clean(s)}" for n, s in enumerate(result["steps"], 1)),
             "### High-risk files\n\nApproving this lets the builder change these, and no other high-risk files:\n\n"
             + ("\n".join(f"- `{f['path']}`: {clean(f['why'])}" for f in files) or "None."),
             "### What could go wrong\n\n" + (bullets(result["risks"]) or "Nothing found."),
             f"### Undoing it\n\n{clean(result['undo'])}", "### How it will be tested\n\n" + bullets(result["checks"])]
    if by_hand:
        result["notes"].append("Agents may never change these, so you'd need to do it by hand: " + ", ".join(by_hand))
    if result["notes"]:
        parts.append("### Worth knowing\n\n" + bullets(result["notes"]))
    parts.append(f"**Next:** if you agree, add the `{APPROVED}` label and building starts. To change the plan, say what in "
                 "a comment, then move the ticket to Todo.")
    gh("label", "create", APPROVED, "--color", "1d76db", "--description", "Build this high-risk ticket as planned", "--force")
    comment(issue, "\n\n".join(parts))
    set_status(issue, "Backlog")


def publish_idea(issue: str, ticket: dict, result: dict) -> None:
    branch = os.environ["BRANCH"]
    problem = push(issue, branch, "idea", ticket["title"], [])
    if problem:
        return give_up(issue, problem)
    verdict = {"build": "Worth building", "drop": "Drop it", "unsure": "Not sure yet"}[result["recommendation"]]
    parts = [f"{MARK}\n## {verdict}", clean(result["answer"]), f"**Why:** {clean(result['why'])}",
             "### What I tried\n\n" + bullets(result["built"]), "### What I learned\n\n" + bullets(result["learned"])]
    if result["limits"]:
        parts.append("### What this doesn't show\n\n" + bullets(result["limits"]))
    parts.append(f"To try it yourself, switch to `{branch}` and see \"Testing without signing in\" in how_to_run.md. "
                 "It's throwaway code, and the branch is deleted when this closes.")
    new = result["ticket"] if result["recommendation"] == "build" else None
    if new:
        parts += ["**Next:** to build it properly, add the `create tickets` label. It opens the ticket below and closes this one.",
                  "---", render_ticket(new, "split", version_of(ticket["title"], ticket["body"]))]
    else:
        parts.append("**Next:** close this, or say what else to try in a comment and move it to Todo.")
    comment(issue, "\n\n".join(parts))
    set_status(issue, "In review")


def publish() -> None:
    """Runs in a fresh checkout of the commit the agent started from."""
    issue, mode = os.environ["ISSUE"], os.environ["MODE"]
    result = json.loads(os.environ.get("RESULT") or "null")
    if not result or (mode != "plan" and not Path(os.environ["PATCH"]).exists()):
        return give_up(issue, "The run didn't finish.")
    if result["status"] == "blocked":
        return give_up(issue, "I stopped before finishing, because I need something from you:\n\n"
                       + (bullets(result["notes"]) or "It didn't say what. The run has the details."))
    {"build": publish_build, "plan": publish_plan, "idea": publish_idea}[mode](issue, api(f"issues/{issue}"), result)


if __name__ == "__main__":
    {"start": start, "publish": publish}[sys.argv[1]]()
