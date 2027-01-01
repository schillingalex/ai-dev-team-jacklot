#!/usr/bin/env bash
set -euo pipefail
umask 077
runner_dir=$(dirname "$(realpath "$0")")
state=${AGENT_RUNNER_HOME:-"$HOME/.agent-runner"}
if [[ $state != /* || $state$runner_dir == *[%$'\n']* ]]; then
    echo "Use absolute paths without % or newlines" >&2
    exit 2
fi
for tool in git gh jq python3 flock timeout bwrap crontab codex; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool" >&2; exit 1; }
done
mkdir -p "$state" "$state/logs" "$state/worktrees" "$state/codex" "$HOME/bin"
chmod 700 "$state" "$state/logs" "$state/worktrees" "$state/codex"
if [[ ! -e $state/config.json ]]; then cp "$runner_dir/config.example.json" "$state/config.json"; fi
if [[ ! -e $state/repos ]]; then cp "$runner_dir/repos.example" "$state/repos"; fi
link=$HOME/bin/agent-runner
if [[ -L $link || ! -e $link ]]; then
    ln -sfn "$runner_dir/agent-runner" "$link"
else
    echo "Existing file at $link, refusing to replace it" >&2
    exit 1
fi

scratch=$(mktemp -d "$state/install-XXXXXX")
trap 'rm -rf "$scratch"' EXIT
if ! LC_ALL=C crontab -l >"$scratch/old" 2>"$scratch/errors"; then
    grep -qi 'no crontab for' "$scratch/errors" || { cat "$scratch/errors" >&2; exit 1; }
fi
python3 -I - "$runner_dir" "$state" "$scratch" <<'PY'
from pathlib import Path
import shlex
import sys
runner, state, temp = map(Path, sys.argv[1:])
block = (runner / "crontab").read_text()
for name, path in [("STATE", state), ("RUNNER", runner / "agent-runner"), ("LOG", state / "cron.log")]:
    block = block.replace("@" + name + "@", shlex.quote(str(path)))
lines = (temp / "old").read_text().splitlines(keepends=True)
output = []
inside = False
for line in lines:
    if line.strip() == "# BEGIN agent-runner":
        if inside:
            sys.exit("nested agent-runner cron block")
        inside = True
    elif line.strip() == "# END agent-runner":
        if not inside:
            sys.exit("unmatched agent-runner cron marker")
        inside = False
    elif not inside:
        output.append(line)
if inside:
    sys.exit("unterminated agent-runner cron block")
(temp / "block").write_text(block)
(temp / "new").write_text("".join(output).rstrip("\n") + ("\n" if output else "") + block)
PY
crontab "$scratch/new"
mv "$scratch/block" "$state/crontab"
echo "Installed. Configure $state/config.json and $state/repos and run agent-runner --dry-run."
