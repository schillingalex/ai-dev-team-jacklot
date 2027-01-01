"""Persistent issue worktrees and selective publication. Run under the tick lock."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

STATE = Path(os.environ["AGENT_RUNNER_HOME"])
SOURCE = Path(os.environ["RUNNER_SOURCE"])
BASE = os.environ["RUNNER_BASE"]
ROOT = STATE / "worktrees"
RUN = Path(os.environ.get("RUNNER_LOG", "."))
ISSUE = os.environ.get("RUNNER_ISSUE")
WORK = ROOT / f"{SOURCE.name}-{ISSUE}"
BRANCH = f"agent/issue-{ISSUE}"
REMOTE = f"refs/remotes/origin/{BRANCH}"
GIT = ["git", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null",
       "-c", "core.fsmonitor=false", "-c", "commit.gpgSign=false", "-c", "push.followTags=false"]


def git(directory, *args, index=None, binary=False):
    env = os.environ.copy()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    data = subprocess.check_output([*GIT, "-C", directory, *args], env=env)
    return data if binary else data.decode().rstrip("\n")


def exists(directory, ref):
    return subprocess.run([*GIT, "-C", directory, "show-ref", "--verify", "--quiet", ref]).returncode == 0


def ancestor(directory, older, newer):
    return subprocess.run([*GIT, "-C", directory, "merge-base", "--is-ancestor", older, newer]).returncode == 0


def registered(path, branch):
    if path.is_symlink() or (path / ".git").is_symlink() or not (path / ".git").is_file():
        return False
    records = git(SOURCE, "worktree", "list", "--porcelain", "-z").split("\0")
    if f"worktree {path}" not in records:
        return False
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return (git(path, "rev-parse", "--show-toplevel") == str(path)
            and common == git(SOURCE, "rev-parse", "--path-format=absolute", "--git-common-dir")
            and git(path, "symbolic-ref", "-q", "HEAD") == f"refs/heads/{branch}")


def files(directory, *args, index=None):
    raw = git(directory, *args, "-z", index=index, binary=True)
    return set(raw.decode().split("\0")) - {""}


def relative(name):
    path = Path(name)
    if (path.is_absolute() or not path.parts or str(path) != name or ".." in path.parts
            or any(part.lower() == ".git" for part in path.parts) or "\0" in name):
        raise ValueError(f"unsafe relative path {name!r}")
    return path


def links(path, patterns):
    result = {}
    for pattern in patterns:
        relative(pattern)
        for src in SOURCE.glob(pattern):
            rel = relative(str(src.relative_to(SOURCE)))
            dst = path / rel
            if (not src.is_file() or src.resolve() != src or dst.parent.resolve() != dst.parent
                    or git(SOURCE, "ls-files", "--", str(rel)) or git(path, "ls-files", "--", str(rel))):
                raise ValueError(f"unsafe setup link {rel}")
            if dst.is_symlink():
                if dst.readlink() != src:
                    raise ValueError(f"setup link collision {rel}")
            elif dst.exists():
                raise ValueError(f"setup file collision {rel}")
            result[str(rel)] = str(src)
    return result


def snapshot():
    if git(WORK, "ls-files", "-u"):
        raise ValueError("unresolved merge")
    dirty = files(WORK, "diff", "--no-renames", "--name-only", "HEAD")
    dirty |= files(WORK, "diff", "--no-renames", "--cached", "--name-only")
    dirty |= files(WORK, "ls-files", "--others", "--exclude-standard")
    result = {}
    for name in dirty:
        path = WORK / relative(name)
        if path.parent.resolve() != path.parent:
            raise ValueError("path crosses a symlink")
        if path.is_symlink():
            result[name] = ["link", os.readlink(path)]
        elif path.is_file():
            result[name] = [path.stat().st_mode, hashlib.sha256(path.read_bytes()).hexdigest()]
        elif not path.exists():
            result[name] = None
        else:
            raise ValueError(f"unsupported file {name}")
    return result


def fetch():
    git(SOURCE, "fetch", "--quiet", "--prune", "--no-tags", "origin",
        "+refs/heads/*:refs/remotes/origin/*")


def prepare(patterns):
    fetch()
    remote = exists(SOURCE, REMOTE)
    if not WORK.exists() and not WORK.is_symlink():
        if exists(SOURCE, "refs/heads/" + BRANCH):
            git(SOURCE, "worktree", "add", "--quiet", str(WORK), BRANCH)
        else:
            start = REMOTE if remote else f"refs/remotes/origin/{BASE}"
            git(SOURCE, "worktree", "add", "--quiet", "--no-track", "-b", BRANCH, str(WORK), start)
    if not registered(WORK, BRANCH):
        raise ValueError("wrong or orphaned worktree")
    setup = links(WORK, patterns)
    if remote and not ancestor(WORK, REMOTE, "HEAD"):
        if not ancestor(WORK, "HEAD", REMOTE):
            raise ValueError("diverged issue branch")
        if set(snapshot()) - setup.keys():
            raise ValueError("dirty worktree needs fast-forward")
        git(WORK, "merge", "--ff-only", "--no-overwrite-ignore", REMOTE)
        setup = links(WORK, patterns)
    for name, src in setup.items():
        dest = WORK / name
        if not dest.is_symlink():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(src)
    before = dict(head=git(WORK, "rev-parse", "HEAD"), files=snapshot(), links=setup)
    (RUN / "before.json").write_text(json.dumps(before))


def validate_result():
    result = json.loads((RUN / "result.json").read_text())
    schema = json.loads(Path(__file__).with_name("result.schema.json").read_text())
    if not isinstance(result, dict) or set(result) != set(schema["required"]):
        raise ValueError("wrong result fields")
    for field, rule in schema["properties"].items():
        value = result[field]
        if rule["type"] == "array":
            if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
                raise ValueError(field)
        elif not isinstance(value, str) or ("enum" in rule and value not in rule["enum"]):
            raise ValueError(field)
    message = result["commit_message"]
    if (not result["summary"].strip() or "\0" in message or len(message.splitlines()) > 1
            or (not message.strip() if result["commit_paths"] else message != "")
            or (not result["question"].strip() if result["status"] == "needs_human"
                else result["question"] != "")):
        raise ValueError("inconsistent result")
    return result


SECRET = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{30,}"
                    rb"|github_pat_[A-Za-z0-9_]{40,}|sk-[A-Za-z0-9_-]{32,}|AKIA[A-Z0-9]{16}")


def commit():
    before = json.loads((RUN / "before.json").read_text())
    if not registered(WORK, BRANCH) or git(WORK, "rev-parse", "HEAD") != before["head"]:
        raise ValueError("branch or worktree changed")
    result = validate_result()
    paths = result["commit_paths"]
    if len(set(paths)) != len(paths):
        raise ValueError("duplicate paths")
    after = snapshot()
    old = before["files"]
    for name in (old.keys() | after.keys()) - set(paths):
        if name not in old or name not in after or old[name] != after[name]:
            raise ValueError(f"undeclared edit {name!r}")
    for name, source in before["links"].items():
        if (WORK / name).readlink() != Path(source):
            raise ValueError("setup link changed")
    if not paths:
        return
    for name in paths:
        path = WORK / relative(name)
        if (name not in after or name in before["links"] or path.is_symlink()
                or path.parent.resolve() != path.parent or path.is_dir()
                or path.name in (".env", ".netrc", "id_rsa", "id_ed25519")
                or path.name.startswith(".env.") and path.name != ".env.example"
                or path.suffix.lower() in (".pem", ".key", ".p12")):
            raise ValueError(f"ineligible commit path {name!r}")
        if path.exists() and SECRET.search(path.read_bytes()):
            raise ValueError("possible secret in commit")
    # Build the candidate in a fresh index. The user's staged changes stay separate.
    index = RUN / "index"
    git(WORK, "read-tree", "HEAD", index=index)
    git(WORK, "add", "-A", "--", *paths, index=index)
    changed = files(WORK, "diff", "--cached", "--name-only", "--no-renames", index=index)
    if set(paths) != changed:
        raise ValueError("staged diff does not match result")
    git(WORK, "commit", "--quiet", "-m", result["commit_message"], index=index)
    git(WORK, "reset", "--quiet", "HEAD", "--", *paths)
    if files(WORK, "diff", "--no-renames", "--name-only", before["head"], "HEAD") != changed:
        raise ValueError("unexpected committed paths")


def push():
    if not registered(WORK, BRANCH):
        raise ValueError("unexpected issue branch")
    base = f"refs/remotes/origin/{BASE}"
    if git(WORK, "rev-list", "--count", f"{base}..HEAD") != "0":
        (RUN / "ahead").touch()
    if exists(WORK, REMOTE):
        if git(WORK, "rev-parse", REMOTE) == git(WORK, "rev-parse", "HEAD"):
            return
        if not ancestor(WORK, REMOTE, "HEAD"):
            raise ValueError("diverged before push")
    elif not (RUN / "ahead").exists():
        return
    git(WORK, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
    (RUN / "pushed").touch()


def cleanup(patterns, dry):
    if not ROOT.is_dir():
        return
    fetched = False
    for path in ROOT.iterdir():
        match = re.fullmatch(re.escape(SOURCE.name) + r"-([1-9][0-9]*)", path.name)
        if not match:
            continue
        number = match[1]
        branch = f"agent/issue-{number}"
        try:
            if not registered(path, branch):
                print(f"Retaining unrecognized worktree {path}")
                continue
            issue = json.loads(subprocess.check_output(
                ["gh", "api", f"repos/{os.environ['RUNNER_REPO']}/issues/{number}"]))
            if issue["state"] != "closed" or "pull_request" in issue:
                continue
            if dry:
                print(f"Cleanup candidate {path}")
                continue
            if not fetched:
                fetch()
                fetched = True
            copies = [f"refs/remotes/origin/{name}" for name in (BASE, branch)]
            if not any(exists(path, ref) and ancestor(path, "HEAD", ref) for ref in copies):
                print(f"Retaining {path} with unpublished commits")
                continue
            setup = links(path, patterns)
            unknown = files(path, "ls-files", "--others") - setup.keys()
            disposable = set()
            if (path / ".venv/pyvenv.cfg").is_file():
                disposable.add(".venv/")
            if (path / "package.json").is_file():
                disposable.add("node_modules/")
            unknown = {name for name in unknown if not name.startswith(tuple(disposable))}
            if unknown or git(path, "diff", "--name-only", "HEAD") or git(path, "diff", "--cached", "--name-only"):
                print(f"Retaining {path} with local edits or unknown files")
                continue
            print(f"Removing closed worktree {path}")
            git(SOURCE, "worktree", "remove", "--force", str(path))
            git(SOURCE, "branch", "-D", branch)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f"Retaining {path}: {error}", file=sys.stderr)


if __name__ == "__main__":
    # A project may choose a .gitattributes filter, but cannot supply its executable.
    filters = subprocess.run(["git", "-C", SOURCE, "config", "--name-only", "--get-regexp",
                              r"^filter\..*\.(clean|smudge|process)$"], capture_output=True, text=True)
    if filters.returncode not in (0, 1):
        sys.exit("cannot inspect Git filters")
    for key in filters.stdout.splitlines():
        GIT.extend(["-c", key + "="])
    action, *patterns = sys.argv[1:]
    if action in ("cleanup", "preview"):
        cleanup(patterns, action == "preview")
    elif action == "prepare":
        prepare(patterns)
    else:
        {"commit": commit, "push": push}[action]()
