"""Run with python3 tests/rehearsal.py on a Linux host with unprivileged user namespaces."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
temp = tempfile.TemporaryDirectory()
home = Path(temp.name)
bin_dir = home / "bin"
bin_dir.mkdir()
state = home / "state"
source = home / "app"
work = state / "worktrees/app-1"
remote = home / "remote"
fixture = home / "github.json"
env = dict(HOME=str(home), AGENT_RUNNER_HOME=str(state), PATH=f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
           GH_TOKEN="publisher-only", SSH_AUTH_SOCK="/publisher", LC_ALL="C.UTF-8")
for name in ["gh", "codex"]:
    shutil.copyfile(ROOT / "tests" / name, bin_dir / name)
    (bin_dir / name).chmod(0o755)
for name in ["bin/codex-code-mode-host", "bin/codex-exec-server",
             "codex-path/rg", "codex-resources/bwrap"]:
    helper = home / name
    helper.parent.mkdir(exist_ok=True)
    helper.write_text("#!/bin/sh\nexit 0\n")
    helper.chmod(0o755)
(home / "codex-package.json").write_text("{}")
for name, content in {
    "crontab": 'if [ "$1" = -l ]; then cat "$HOME/cron"; else cp "$1" "$HOME/cron"; fi',
    "timeout": 'shift 2; exec /usr/bin/timeout --kill-after=1s 2s "$@"'
}.items():
    (bin_dir / name).write_text("#!/bin/sh\n" + content + "\n")
    (bin_dir / name).chmod(0o755)


def run(*args, rc=0):
    p = subprocess.run(args, cwd=home, env=env, text=True, capture_output=True, timeout=90)
    if p.returncode != rc:
        print(p.stdout, p.stderr)
        for log in sorted((state / "logs").glob("*"), key=lambda f: f.stat().st_mtime)[-1:]:
            for path in log.iterdir():
                if path.name in ("errors", "stderr", "runner.log"):
                    print(path.name, path.read_text())
        raise AssertionError((args, p.returncode, rc))
    return p.stdout.strip()


def git(path, *args):
    return run("git", "-C", path, *args)


def read():
    return json.loads(fixture.read_text())


def queue(mode, trigger=True):
    data = read()
    data["issue"]["body"] = mode
    if trigger:
        data["issue"]["labels"].append({"name": "agent"})
    fixture.write_text(json.dumps(data))


def tick(label, rc=0):
    output = run("agent-runner", rc=rc)
    if read()["history"][-2:] != [["agent-wip", "other"], [label, "other"]]:
        raise AssertionError(read())
    print("ok", read()["issue"]["body"], label, flush=True)
    return output


def verify_settings(model, effort):
    log = next(path for path in (state / "logs").iterdir()
               if (path / "model").read_text().strip() == model)
    assert (log / "reasoning_effort").read_text().strip() == effort
    assert json.loads((log / "events.jsonl").read_text()) == {
        "model": model, "reasoning_effort": effort
    }


(home / "cron").write_text("# unrelated\n")
run(ROOT / "install.sh")
run("git", "init", "--bare", "-b", "main", remote)
run("git", "init", "-b", "main", source)
git(source, "config", "user.name", "Runner")
git(source, "config", "user.email", "test@example.com")
(source / ".gitignore").write_text(".env.local\n")
(source / ".env.local").write_text("development only")
for name in ["file", "local", "staged"]:
    (source / name).write_text("baseline\n")
git(source, "add", ".")
git(source, "commit", "-m", "Base")
git(source, "remote", "add", "origin", str(remote))
git(source, "push", "origin", "main")
(state / "repos").write_text("~/app .env.*\n")
issue = dict(number=1, title="Example", body="initial", html_url="https://example/1",
             state="open", labels=[{"name": "other"}, {"name": "agent"}])
fixture.write_text(json.dumps({"issue": issue, "pr": None, "reviews": [], "history": [],
                               "issues/1/comments": [], "issues/2/comments": [], "labels": []}))
config = state / "config.json"
assert json.loads(config.read_text())["reasoning_effort"] == "medium"
for bad in ["{}", "{", '{"model":false}', '{"model":"  "}']:
    config.write_text(bad)
    run("agent-runner", rc=2)
for bad in ["", "HIGH", "typo", False, None, 1, ["low"]]:
    config.write_text(json.dumps({"model": "first", "reasoning_effort": bad}))
    run("agent-runner", rc=2)
assert not read()["labels"] and not read()["history"]
config.write_text('{"model":"first"}')
run(ROOT / "install.sh")
assert (home / "cron").read_text().count("# BEGIN agent-runner") == 1
assert "# unrelated" in (home / "cron").read_text()
assert "model first, effort medium" in run("agent-runner", "--dry-run")
assert not read()["history"] and not work.exists() and not list((state / "logs").iterdir())
with (state / "lock").open("w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    assert "in progress" in run("agent-runner")
tick("agent-pr")
assert git(source, "status", "--porcelain") == ""
assert git(remote, "show", "agent/issue-1:file").endswith("initial")
verify_settings("first", "medium")
config.write_text('{"model":"second","reasoning_effort":"high"}')
(work / "local").write_text("unstaged")
(work / "staged").write_text("staged")
git(work, "add", "staged")
queue("revision", False)
data = read()
data["reviews"] = [dict(node_id=id_, user={"login": login}, state=status, body="")
                   for id_, login, status in [("draft", "maintainer", "PENDING"),
                                              ("approval", "maintainer", "APPROVED"),
                                              ("reader", "reader", "COMMENTED")]]
fixture.write_text(json.dumps(data))
assert "idle" in run("agent-runner")
data["reviews"].append(dict(node_id="review", user={"login": "maintainer"},
                            state="CHANGES_REQUESTED", body="feedback"))
fixture.write_text(json.dumps(data))
revision_output = tick("agent-pr")
assert "model second, effort high" in revision_output
assert "idle" in run("agent-runner")
assert git(work, "diff", "--cached", "--name-only") == "staged"
assert git(work, "diff", "--name-only") == "local"
assert git(remote, "show", "agent/issue-1:staged") == "baseline"
verify_settings("second", "high")
config.write_text('{"model":"third","reasoning_effort":"low"}')
head = git(work, "rev-parse", "HEAD")
queue("answer", False)
data = read()
data["pr"]["labels"] = [{"name": "agent"}]
fixture.write_text(json.dumps(data))
tick("agent-pr")
verify_settings("third", "low")
assert not read()["pr"]["labels"] and git(work, "rev-parse", "HEAD") == head
data = read()
data["issue"]["labels"].extend([{"name": "agent-wip"}, {"name": "agent"}])
fixture.write_text(json.dumps(data))
assert "idle" in run("agent-runner")
data["issue"]["labels"].remove({"name": "agent-wip"})
data["late_review"] = True
fixture.write_text(json.dumps(data))
tick("agent-pr")
assert "PR review" in run("agent-runner", "--dry-run")
tick("agent-pr")
assert "idle" in run("agent-runner")
for mode in ("broken", "unsafe", "timeout"):
    queue(mode)
    tick("agent-failed", 1)
time.sleep(2)
assert not (work / "escaped").exists()
queue("blocked")
tick("agent-needs-human")
assert git(remote, "show", "agent/issue-1:file").endswith("progress")
data = read()
data.update(pr=None, fail_pr=True)
fixture.write_text(json.dumps(data))
queue("create")
tick("agent-failed", 1)
data = read()
data["fail_pr"] = False
fixture.write_text(json.dumps(data))
queue("answer")
tick("agent-pr")
assert read()["pr"]
hook = remote / "hooks/pre-receive"
hook.write_text("#!/bin/sh\nexit 1\n")
hook.chmod(0o755)
queue("rejected")
tick("agent-failed", 1)
assert git(work, "show", "HEAD:file").endswith("rejected")
assert git(remote, "show", "agent/issue-1:file").endswith("create")
hook.unlink()
queue("answer")
tick("agent-pr")
assert git(remote, "show", "agent/issue-1:file").endswith("rejected")
queue("undeclared")
tick("agent-failed", 1)
assert git(remote, "show", "agent/issue-1:file").endswith("rejected")
remote_head = git(remote, "rev-parse", "agent/issue-1")
git(remote, "update-ref", "refs/heads/agent/issue-1", git(remote, "rev-parse", "main"))
other = home / "other"
run("git", "clone", remote, other)
git(other, "-c", "user.email=test@example.com", "-c", "user.name=Other",
    "commit", "--allow-empty", "-m", "Diverged")
git(other, "push", "origin", "HEAD:agent/issue-1")
queue("answer")
tick("agent-failed", 1)
assert git(work, "rev-parse", "HEAD") == remote_head
git(remote, "update-ref", "refs/heads/agent/issue-1", remote_head)
data = read()
data["issue"]["state"] = "closed"
data["pr"] = None
fixture.write_text(json.dumps(data))
assert "Retaining" in run("agent-runner") and work.exists()
git(work, "restore", "--source=HEAD", "--staged", "--worktree", ".")
(work / "outside").unlink()
assert "Cleanup candidate" in run("agent-runner", "--dry-run")
assert "Removing closed" in run("agent-runner") and not work.exists()
assert "agent/issue-1" not in git(source, "branch", "--list")
print("Linux rehearsal passed")
