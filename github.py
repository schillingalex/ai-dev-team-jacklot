"""GitHub reads, dispatch snapshots, and publication for agent-runner."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

STATE = Path(os.environ["AGENT_RUNNER_HOME"])
LEDGER = STATE / "reviews-seen"
LABELS = {"agent-wip": "FBCA04", "agent-pr": "0E8A16",
          "agent-needs-human": "5319E7", "agent-failed": "B60205"}
REPO = os.environ.get("RUNNER_REPO")
ROOT = f"repos/{REPO}"
RUN = Path(os.environ.get("RUNNER_LOG", "."))
NUMBER = os.environ.get("RUNNER_ISSUE")
BRANCH = f"agent/issue-{NUMBER}"


def gh(*args, data=None):
    return subprocess.check_output(["gh", *args], text=True, input=data)


def api(path, body=None, method="POST"):
    if body is None:
        return json.loads(gh("api", path))
    output = gh("api", path, "--method", method, "--input", "-", data=json.dumps(body))
    return json.loads(output) if output.strip() else None


def pages(path):
    # gh emits one JSON array per page, including for an empty list.
    decoder = json.JSONDecoder()
    raw = gh("api", "--paginate", f"{ROOT}/{path}")
    offset = 0
    while offset < len(raw):
        if raw[offset].isspace():
            offset += 1
            continue
        page, offset = decoder.raw_decode(raw, offset)
        if not isinstance(page, list):
            raise ValueError("unexpected GitHub response")
        yield from page


def labels(obj):
    return {item["name"] for item in obj["labels"]}


def ensure_labels():
    existing = {item["name"] for item in pages("labels")}
    for label, color in LABELS.items():
        if label not in existing:
            api(f"{ROOT}/labels", {"name": label, "color": color})


def seen():
    return set(LEDGER.read_text().splitlines()) if LEDGER.exists() else set()


def review_key(pr, review):
    return f"{REPO}#{pr} {review['node_id']}"


def matches(pr):
    return (pr["head"]["repo"] or {}).get("full_name") == REPO


def discover():
    jobs = {}
    for issue in pages("issues?state=open&labels=agent"):
        if "pull_request" not in issue and "agent-wip" not in labels(issue):
            jobs[issue["number"]] = ["issue label"]
    recorded = seen()
    runner = None
    permissions = {}
    for pr in pages("pulls?state=open"):
        match = re.fullmatch(r"agent/issue-([1-9][0-9]*)", pr["head"]["ref"])
        if not match or not matches(pr):
            continue
        number = int(match[1])
        reasons = []
        if "agent" in labels(pr):
            reasons.append("PR label")
        for review in pages(f"pulls/{pr['number']}/reviews"):
            login = (review["user"] or {}).get("login")
            state = review["state"].upper()
            if not login or review_key(pr["number"], review) in recorded:
                continue
            if state not in ("COMMENTED", "CHANGES_REQUESTED") and not (
                    state == "APPROVED" and (review["body"] or "").strip()):
                continue
            if runner is None:
                runner = api("user")["login"]
            if login == runner:
                continue
            if login not in permissions:
                access = api(f"{ROOT}/collaborators/{quote(login, safe='')}/permission")
                permissions[login] = access["permission"] in ("write", "admin", "maintain")
            if permissions[login]:
                reasons.append("PR review")
                break
        if reasons:
            issue = api(f"{ROOT}/issues/{number}")
            if eligible(issue):
                jobs.setdefault(number, []).extend(reasons)
    for number, reasons in sorted(jobs.items()):
        print(number, ", ".join(reasons))


def eligible(issue):
    return ("pull_request" not in issue and issue["state"] == "open"
            and "agent-wip" not in labels(issue))


def open_pr():
    head = quote(f"{REPO.split('/')[0]}:{BRANCH}", safe="")
    prs = [p for p in pages(f"pulls?state=open&head={head}")
           if matches(p) and p["head"]["ref"] == BRANCH]
    if len(prs) > 1:
        raise ValueError("multiple open PRs for the issue branch")
    return prs[0] if prs else None


def claim():
    issue = api(f"{ROOT}/issues/{NUMBER}")
    if not eligible(issue) or ("PR" not in os.environ["RUNNER_REASON"]
                               and "agent" not in labels(issue)):
        sys.exit(3)
    (RUN / "issue.json").write_text(json.dumps(issue))
    previous = labels(issue) - set(LABELS) - {"agent"}
    api(f"{ROOT}/issues/{NUMBER}/labels", {"labels": sorted(previous | {"agent-wip"})}, "PUT")


def connection(node, kind, field, selection):
    query = """
    query($id: ID!, $cursor: String) {
      node(id: $id) { ... on TYPE {
        FIELD(first: 50, after: $cursor) {
          pageInfo { hasNextPage endCursor }
          nodes { SELECTION }
        }
      } }
    }""".replace("TYPE", kind).replace("FIELD", field).replace("SELECTION", selection)
    cursor = None
    while True:
        response = api("graphql", {"query": query, "variables": {"id": node, "cursor": cursor}})
        if response.get("errors"):
            raise ValueError("incomplete PR review context")
        result = response["data"]["node"][field]
        yield from result["nodes"]
        if not result["pageInfo"]["hasNextPage"]:
            break
        cursor = result["pageInfo"]["endCursor"]


def threads(pr, review_ids):
    for thread in connection(pr["node_id"], "PullRequest", "reviewThreads",
                             "id path line originalLine isResolved isOutdated"):
        comments = []
        for item in connection(thread["id"], "PullRequestReviewThread", "comments",
                               "author { login } body createdAt state diffHunk pullRequestReview { id }"):
            review = item.pop("pullRequestReview")
            if item.pop("state") == "PENDING" or (review and review["id"] not in review_ids):
                continue
            diff = item.pop("diffHunk")
            if not comments:
                thread["diff"] = "\n".join((diff or "").splitlines()[-6:])
            comments.append(item)
        if comments:
            yield dict(thread, comments=comments)


def comments(number):
    return [{"author": (c["user"] or {}).get("login"), "time": c["created_at"], "body": c["body"]}
            for c in pages(f"issues/{number}/comments")]


def context():
    issue = json.loads((RUN / "issue.json").read_text())
    task = {key: issue[key] for key in ("number", "title", "body", "html_url")}
    task.update(repository=REPO, branch=BRANCH, worktree=os.environ["RUNNER_WORKTREE"],
                trigger=os.environ["RUNNER_REASON"], comments=comments(NUMBER))
    pr = open_pr()
    if pr:
        number = pr["number"]
        (RUN / "pr").write_text(str(number))
        recorded = seen()
        reviews = []
        for r in pages(f"pulls/{number}/reviews"):
            if r["state"].upper() == "PENDING":
                continue
            reviews.append(dict(author=(r["user"] or {}).get("login"), time=r.get("submitted_at"),
                                state=r["state"], body=r["body"], node_id=r["node_id"],
                                new=review_key(number, r) not in recorded))
        task["pr"] = dict(number=number, url=pr["html_url"], labeled="agent" in labels(pr),
                          reviews=reviews, comments=comments(number),
                          threads=list(threads(pr, {r["node_id"] for r in reviews})))
    (RUN / "task.json").write_text(json.dumps(task))


def consume():
    pr = json.loads((RUN / "task.json").read_text()).get("pr")
    if not pr:
        return
    if pr["labeled"]:
        api(f"{ROOT}/issues/{pr['number']}/labels/agent", {}, "DELETE")
    entries = seen()
    entries.update(review_key(pr["number"], r) for r in pr["reviews"])
    temp = LEDGER.with_suffix(".tmp")
    temp.write_text("".join(entry + "\n" for entry in sorted(entries)))
    temp.replace(LEDGER)


def comment(number, body):
    api(f"{ROOT}/issues/{number}/comments", {"body": body})


def publish():
    result = json.loads((RUN / "result.json").read_text())
    task = json.loads((RUN / "task.json").read_text())
    pushed = (RUN / "pushed").exists()
    if result["status"] == "needs_human":
        message = result["question"]
        if (RUN / "ahead").exists():
            message += f"\n\nProgress on `{BRANCH}`."
        print(message + "\n\nReply and re-add 'agent' to continue.")
        return
    pr = open_pr()
    summary = result["summary"]
    if pr and not pushed:
        print(summary)
        return
    if result["decisions"]:
        summary += "\n\n### Agent decisions\n" + "\n".join("- " + s for s in result["decisions"])
    if pr:
        comment(pr["number"], summary)
        print("Updated " + pr["html_url"])
    elif (RUN / "ahead").exists():
        created = api(f"{ROOT}/pulls", {"title": task["title"], "base": os.environ["RUNNER_BASE"],
                                        "head": BRANCH, "body": f"Closes #{NUMBER}\n\n{summary}"})
        print("Opened " + created["html_url"])
    else:
        sys.exit(4)


def finish(label, message):
    failures = []
    try:
        issue = api(f"{ROOT}/issues/{NUMBER}")
        current = labels(issue) - set(LABELS)
        api(f"{ROOT}/issues/{NUMBER}/labels", {"labels": sorted(current | {label})}, "PUT")
    except Exception as error:
        failures.append(f"label {label}: {error}")
    targets = [NUMBER]
    if "PR" in os.environ["RUNNER_REASON"] and (RUN / "pr").exists():
        if label != "agent-pr" or not (RUN / "pushed").exists():
            targets.append((RUN / "pr").read_text())
    for target in targets:
        try:
            comment(target, message)
        except Exception as error:
            failures.append(f"comment #{target}: {error}")
    if failures:
        sys.exit("\n".join(failures))


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "finish":
        finish(sys.argv[2], sys.stdin.read())
    else:
        {"labels": ensure_labels, "discover": discover, "claim": claim, "context": context,
         "consume": consume, "publish": publish}[action]()
