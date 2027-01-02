This is an AI-generated implementation of [Jack Lot's AI dev team concept](https://themoderncoder.com/my-autonomous-ai-dev-team/)

The [original repository](https://github.com/JackLot/devbox/tree/main/agent-runner) uses Claude Code. This implementation uses Codex CLI.

# GitHub issue runner

Add the `agent` label to an open GitHub issue to queue it for Codex. A Linux
cron job checks all configured repositories every 15 minutes and processes
one issue at a time.

The runner marks the issue `agent-wip` and gives Codex the issue discussion
and any PR feedback. Codex edits and tests the code in a persistent worktree
at `~/.agent-runner/worktrees/<checkout>-N`, where N is the issue number.
The runner validates the result, commits selected files, pushes the branch
and opens or updates a PR for you to review and merge.

When the issue closes, the next run checks whether it can safely remove the
worktree and local branch.

## GitHub label lifecycle

Create the `agent` label manually in each configured repository. The runner
creates the four status labels automatically if they are missing during a
regular run.

| Label | Meaning | Maintainer action |
| --- | --- | --- |
| `agent` | Queues an open issue or requests another run from its open runner PR. | Apply it to start work. For a follow-up, leave a comment on the issue or PR and reapply it there. |
| `agent-wip` | The runner has claimed the issue. While this label is present, the issue cannot be claimed again. | Wait for the run to finish. If the label is stale, verify the worker has stopped before removing it and reapplying `agent`. |
| `agent-pr` | The runner opened or updated a PR, or answered a follow-up on an existing PR. | Review and merge the PR when ready. To request another pass, submit a review with feedback or comment and reapply `agent`. |
| `agent-needs-human` | Codex needs a maintainer decision or input to proceed. | Answer the question in the issue or PR discussion and reapply `agent`. |
| `agent-failed` | The runner encountered an error while processing the claimed issue. | Read the failure comment and the referenced run log, fix the problem, and reapply `agent`. |

The runner removes `agent` from the issue when it claims it and from the PR
when it consumes the queued PR feedback. The four status labels go on the
issue. Each new status replaces the previous runner status.

## Prepare the host

Use a dedicated unprivileged Linux account with Bash 4+, Git 2.35+, Python 3.10+
(standard library), GitHub CLI, jq, util-linux flock, GNU coreutils, cron and
Bubblewrap with enabled unprivileged user namespaces. Install the **native
Codex CLI 0.180.0 package** under `/opt/codex/0.180.0`. Keep `codex`,
`codex-code-mode-host` and `codex-exec-server` together in its `bin/`
directory and preserve the bundled resources. The worker mounts these
executables and selected package files read-only. The cron path
also includes `$HOME/bin`, `/usr/local/bin`, `/usr/bin` and `/bin`. Put project tooling under
`/usr` and provision dependencies for offline use.

Give the publisher a Git identity, authenticated Git transport, and a GitHub
user account with repository-scoped Contents, Issues and Pull Requests write
permissions and access to read collaborator permissions. Protect the default
branch. Use credential-free remote URLs and keep publisher credentials outside
the checkout, Git metadata and system tool directories. The runner reads
`origin` and publishes to `agent/issue-N`.

The worker starts with a clean environment and private home, PID namespace and
temporary directory. Bubblewrap mounts the issue worktree writable, Git metadata
and setup files read-only, and a dedicated Codex profile for model access.
Codex runs with network access for its client and offline workspace-write tools.
Use a fresh profile with file-backed Codex login and no trusted projects, plugins
or external services. Only link configuration suitable for model access.

## Install

For a step-by-step installation that tests the runner on its own repository
before enabling cron, follow the [VPS deployment walkthrough](jacklot-vps.md).

Run the following from the directory containing the runner. Set
`AGENT_RUNNER_HOME` to an absolute private directory outside the checkouts
before setup to customize state. Keep that setting for manual runs.

```bash
export PATH="/opt/codex/0.180.0/bin:$HOME/bin:$PATH"
export AGENT_RUNNER_HOME="${AGENT_RUNNER_HOME:-$HOME/.agent-runner}"
umask 077
mkdir -p "$AGENT_RUNNER_HOME/codex"
gh auth status
CODEX_HOME="$AGENT_RUNNER_HOME/codex" codex login
./install.sh
```

The installer immediately registers the cron block. The blank model and empty
checkout list prevent new installations from claiming issues until configured.
Reinstallation preserves both files.

## Configure the model and repositories

Edit `$AGENT_RUNNER_HOME/config.json` (default `~/.agent-runner/config.json`).
Use a model ID and reasoning level available to the runner's Codex account.

```json
{
  "model": "gpt-6.2-sol",
  "reasoning_effort": "medium"
}
```

`model` is required. `reasoning_effort` accepts `low`, `medium` or `high` and
defaults to `medium` when omitted. Invalid values stop the run before it
claims an issue. The runner reads both settings once per invocation and
passes them as `--model` and `--effort` to Codex for every issue and PR
follow-up. Changes take effect on the next invocation.

Add one checkout per line to `$AGENT_RUNNER_HOME/repos`. Use
absolute paths or a leading `~/`, unique checkout basenames, and whitespace-free
paths and patterns. Optional setup globs select untracked regular files.

```text
~/app .env.local
~/website
```

Run `agent-runner --dry-run` to inspect the model, effort, queue and cleanup candidates.
Run `agent-runner` to process a tick immediately. Review `cron.log` and private
`logs/<run>/` files for errors, Codex events, captured context and the result.
Treat logs as sensitive. The worker timeout is one hour.

## Follow up and recover

- Comment on an issue or its PR and reapply `agent` there. A submitted review
  by a maintainer with write access can also trigger a revision. The runner
  records dispatched review IDs in `reviews-seen`.
- Answer an `agent-needs-human` question or address an `agent-failed` problem
  and reapply `agent`. A rejected push leaves local commits available for retry.
  For a stale `agent-wip`, first verify the worker has stopped, then remove
  that label and requeue.
- Edit the issue worktree between runs. Codex sees those edits. Only paths
  listed in the validated result enter the commit, including any earlier edits
  in those files. Cleanup retains unknown files, tracked edits and unverified
  commits. Treat root `node_modules/` in a Node project and a root Python
  `.venv/` as disposable. Review any retained checkout after closure.
- To pause, remove the marked agent-runner block with `crontab -e`. Reinstall
  to restore it.

## Verify

On a Linux host with the prerequisites, run `python3 tests/rehearsal.py`.
It creates a temporary local Git remote and exercises the installer, lock,
worker isolation, GitHub transitions and retries with fake crontab, GitHub
and Codex commands. The tests use a short timeout.

Before live use, rehearse under the cron account on a private disposable repo.
Check a labeled issue through PR creation, a review revision, human merge
and cleanup. Verify the pinned model can edit, build and test in the worktree
and its tool commands cannot access publisher credentials or push.
