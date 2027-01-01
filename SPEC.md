# Jack Lot’s autonomous issue runner with Codex CLI

## Goal

On an always-on Linux host, poll GitHub every 15 minutes. A maintainer queues a small, well-scoped issue by adding `agent`. The runner creates or reuses a local Git worktree for that issue, runs one unattended coding agent, and publishes the resulting branch and pull request. Maintainers review and merge the PR. They can ask for revisions on GitHub or edit the same worktree locally. A closing PR closes the issue, which makes the local workspace eligible for cleanup on the next tick.

Use the article for the workflow and the repository for concrete behavior, including PR-triggered follow-ups, comment-only answers, the structured outcome, and shared runner notes. The runner is a Bash script driven by cron, Git and `gh`. GitHub labels are the queue, and local files hold the worktrees, logs, and review IDs. The runner has one worker across all configured repositories. [Article](https://themoderncoder.com/my-autonomous-ai-dev-team/) · [Upstream README](https://github.com/JackLot/devbox/blob/main/agent-runner/README.md) · [Upstream script](https://github.com/JackLot/devbox/blob/main/agent-runner/agent-runner)

## CLI decision

**Use Codex CLI with `codex exec`.** Both CLIs support non-interactive execution in a repository and JSONL event logs. Codex also accepts a JSON Schema for the final model response and writes that response to a separate file. Codex’s OS sandbox and non-interactive approval policy also fit a worker that edits and tests locally while the runner owns GitHub credentials. [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) · [Codex CLI reference](https://learn.chatgpt.com/docs/cli/reference)

| Requirement | Implementation |
| --- | --- |
| Unattended local run | Start one `codex exec` with the configured model, an explicit worktree directory, prompt on stdin, and approval policy `never`. |
| Persistent issue state | Use the same Git worktree and branch on each run. Give each invocation a fresh prompt built from current GitHub context. |
| Machine-readable result and audit trail | Capture `--json` events and stderr separately. Validate the final JSON file produced by `--output-schema` and `--output-last-message`. |
| Local changes and GitHub delivery | Codex edits and tests. The runner commits selected changes and performs authenticated fetch, push, and GitHub writes. |

## Installation and state

Implement `agent-runner`, `install.sh`, `crontab`, `config.example.json`, `repos.example`, a prompt template and a result schema. Require Bash 4+, Git, `gh`, `jq`, `flock`, a timeout mechanism that can stop the whole worker, cron, and a pinned Codex CLI release. Provision Codex authentication and repository-scoped GitHub authentication before enabling cron. Smoke-test the pinned binary with the configured model and the project’s build on the target Linux host.

- `install.sh` creates a private state directory, seeds `config.json` and `repos` from their example files only when each destination is absent, links the runner into `~/bin`, and installs or replaces a marked block in the runner account’s user crontab. Preserve unrelated entries. The block sets an explicit `PATH` and calls the absolute runner path on `*/15 * * * *`. Save a copy of the block in state and append run summaries to `cron.log`. [Upstream installer](https://github.com/JackLot/devbox/blob/main/agent-runner/install.sh) · [Upstream crontab](https://github.com/JackLot/devbox/blob/main/agent-runner/crontab)
- `AGENT_RUNNER_HOME` defaults to `~/.agent-runner`. Store `config.json`, `repos`, `crontab`, `cron.log`, `lock`, `worktrees/`, `logs/`, and `reviews-seen` there. Use owner-only permissions for state and logs. Support a distinct state directory for rehearsals.
- `config.json` requires a top-level `model` string containing the Codex model ID. Seed the example with `{"model": ""}` so the operator chooses a model available to the configured Codex account. Read it once per invocation and use that value across all repositories, initial issue runs, and PR follow-ups. A change takes effect on the next invocation. If the file is missing, malformed, or has a missing, blank, or non-string `model`, exit with a configuration error before claiming any work. Report the selected model in the dry-run output and at the start of each agent run.
- `repos` has one local checkout per line, followed by optional checkout-relative globs for untracked setup files. Ignore blank lines and `#` comments, expand a leading `~`, and parse the entries as data. Resolve the GitHub repository from `origin` and look up its default branch on GitHub. Reject duplicate checkout basenames because the upstream worktree layout keys on the basename. [Upstream configuration example](https://github.com/JackLot/devbox/blob/main/agent-runner/repos.example)
- `agent-runner` runs a tick immediately. `agent-runner --dry-run` prints eligible issues, trigger reasons, branch and proposed base, and any cleanup candidates. Use read-only GitHub and Git queries. Leave labels, comments, review history, worktrees, refs and run logs untouched. A real tick holds one nonblocking `flock` across discovery, execution, publishing and cleanup. An overlapping tick exits successfully with a short message.

## Discovery and claim

1. Provision the four status labels idempotently on the first real tick for each repo. A maintainer creates the `agent` trigger label. Run closed-issue cleanup and discover work for the repo, then process the queue serially before moving to the next repo.
2. Discover open issues labeled `agent`. Also inspect open, same-repository PRs whose head branch matches `^agent/issue-[0-9]+$`. The suffix identifies the issue. An `agent` label on such a PR queues the issue. A PR discussion comment by itself does not queue a run.
3. An unseen, submitted review queues the issue if the reviewer has repository write access and the review is `COMMENTED`, `CHANGES_REQUESTED`, or `APPROVED` with a nonblank body. Ignore pending or dismissed reviews, bare approvals, reviews from the runner identity, and reviews from users without write access. Use GitHub’s repository permission as the authority for write access. Treat replies submitted as single-comment reviews like other submitted reviews.
4. Deduplicate by repository and issue number. Several triggers in one tick produce one run with all captured feedback. Recheck that the issue is open and lacks `agent-wip` before claiming it. Add `agent-wip`, remove the issue’s `agent` and any previous terminal status, and leave unrelated labels in place.
5. Fetch the issue title, body, URL and full comment history. If the branch has an open PR, include its URL, discussion, submitted review summaries and inline threads. Include author, timestamp, file, current or original line, a short diff hunk, and resolved/outdated markers. Mark reviews absent from the ledger as new. Paginate GitHub results, including the review data and threads, so older open work cannot disappear behind a page limit.
6. After capturing context and preparing the worktree, consume the PR label and record the submitted review IDs that were included in the dispatch snapshot, keyed by repository and PR. Capture an existing PR’s feedback even on an issue-triggered run. Keep feedback that arrives after the snapshot eligible for a later tick. The ledger records dispatch, so a failed run requires a fresh trigger or an operator requeue. If context retrieval fails before dispatch, finish the issue as failed and preserve the PR triggers that were not captured.

| Issue label | Meaning and operator action |
| --- | --- |
| `agent` | Queued. Add it after the issue is ready, to follow up, or to retry. |
| `agent-wip` | Claimed. If a host interruption leaves it behind, confirm the runner and worker have stopped, remove `agent-wip`, and re-add `agent`. |
| `agent-pr` | PR opened or updated, or a follow-up answered. Review the PR. |
| `agent-needs-human` | The agent asked a specific question. Reply on GitHub and re-add `agent`, or submit qualifying PR feedback. |
| `agent-failed` | Setup, execution, validation, commit or delivery failed. Inspect the worktree and log, then requeue. |

## Worktree lifecycle

- Use `worktrees/<checkout-basename>-<issue-number>` on `agent/issue-<issue-number>`. Fetch `origin` before a real run. On first allocation use `origin/agent/issue-N` if present, otherwise `origin/<default>`. Reattach an existing local issue branch when it contains work and the branch is available. Preserve the main checkout’s branch, index and working files.
- Validate that a reused path is a registered worktree for the configured checkout and that it is on the expected branch. Reuse its contents, including installed dependencies, local commits and staged or unstaged updates. If the remote issue branch is ahead, fast-forward a clean worktree only. Preserve local-only commits. Mark remote divergence, a dirty worktree requiring a fast-forward, an unexpected branch, or orphaned metadata as a recoverable failure with the path for inspection. Never reset a dirty worktree to begin a run.
- Resolve the configured setup globs within the source checkout. Link only untracked paths of the expected type, with targets confined to that checkout. Keep links at their relative paths, prefer Git-ignored destinations, and reject collisions with tracked files or existing unrelated files. Provision only files the worker is allowed to read. Reuse a correct link. Setup and dependencies survive follow-up runs.
- For each registered issue worktree, verify the issue is closed before removing the worktree and its local `agent/issue-N` branch. Remove known runner-generated links and disposable dependency artifacts as part of cleanup. Defer cleanup when there are unknown local files, staged or unstaged edits, or commits without a verified remote or merged copy. Log the reason and leave the worktree available for recovery. Preserve the remote branch and run logs. A failed GitHub lookup leaves the worktree in place.

## Agent invocation and contract

Illustrative argv for the pinned runtime. The parent creates absolute run paths outside the checkout and supervises the command and its descendants.

```bash
codex --ask-for-approval never exec \
  --model "$model" --cd "$worktree" --sandbox workspace-write --no-subagents \
  --json --output-schema "$schema" --output-last-message "$result" - \
  < "$prompt" > "$events" 2> "$stderr_log"
```

Use a dedicated Codex configuration with network access disabled for model tool commands and project hooks, project MCP servers, and external connectors disabled or blocked by the deployment policy. The agent needs its normal model connection, project files, and project tooling. Stage dependencies in trusted setup where the project requires Internet access. The worker must be unable to read the publisher’s credential store or inherit its GitHub tokens, SSH or signing-agent sockets, or ambient credentials. Use separate OS identities or isolation with only the required filesystem mounts and credentials. Use protected GitHub branches and repository-scoped credentials with Issues and Pull Requests write access and the Contents permissions needed to push issue branches. Verify these boundaries with the target host and authentication method before enabling cron. Use disposable development configuration for linked setup files. [Codex approvals and sandbox](https://learn.chatgpt.com/docs/agent-approvals-security) · [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-advanced)

The prompt identifies the repo, issue, trigger and persistent worktree. Include the issue and review history as delimited task data. The issue sets the objective. Feedback can clarify it and request revisions, and the agent should cross-check review timestamps against Git history and account for resolved or outdated threads. Apply the repository’s `AGENTS.md` instructions, explicitly read `RUNNER-AGENTS.md` when present, and keep the change focused. Run relevant project tests/builds and verify applicable UI changes at desktop and mobile widths with the available headless browser. Record failed or unavailable checks. Add short, reusable unattended-run lessons to `RUNNER-AGENTS.md` when warranted, so the reviewer can evaluate those changes in the PR. [Codex instruction discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md)

The agent decides routine ambiguities and logs its decisions. Use `needs_human` only when the goal cannot be inferred, a required dependency or access is unavailable, or a consequential choice needs the maintainer. Leave useful progress and give a specific question with a proposed answer where possible. If the request only asks for an explanation, answer in the summary and leave the worktree contents alone.

The final response is a single object with all properties required and `additionalProperties: false`:

| Field | Type and contract |
| --- | --- |
| `status` | `done` or `needs_human`. |
| `summary` | Markdown. For code, open with the change in one or two sentences, followed by `### Audit` when manual checks are useful. Then add `### Code changes` and `### Agent-run verification` below a divider. For a comment-only answer, put the answer first. |
| `decisions` | Array of short strings, empty when there are none. The runner appends these as `### Agent decisions` in PR bodies and update comments. |
| `question` | A nonblank question for `needs_human`, empty for `done`. |
| `commit_message` | A concise subject when `commit_paths` is nonempty, empty otherwise. |
| `commit_paths` | Array of exact repo-relative file paths for intended changes, including `RUNNER-AGENTS.md` when edited. For a rename, include both paths. Use an empty array for an answer-only run. |

The last two fields let the runner commit while the agent uses `workspace-write`. Codex can protect both the worktree’s `.git` pointer and the Git directory behind it; writing shared Git metadata would broaden the worker’s access. Validate a successful process exit and the separate final JSON file, including the field relationships, before using any result. Reject missing or malformed results and unsupported statuses. Keep events, stderr and the result by run ID for audit. [Codex protected paths](https://learn.chatgpt.com/docs/agent-approvals-security#protected-paths-in-writable-roots) · [Structured output](https://learn.chatgpt.com/docs/non-interactive-mode#create-structured-outputs-with-a-schema)

## Commit and publish

- Snapshot the branch and worktree status before dispatch. During the run the worktree belongs to the worker. Before committing, confirm the worktree, branch and expected starting `HEAD` still match. Treat each declared path as literal. Reject directories, traversal, metadata, configured setup links, ignored untracked files and detected secrets. Reject a result that claims new edits but leaves new tracked or publishable changes outside its declared paths. Preserve unrelated edits and staging from before the run. Pre-existing issue edits are candidates only when explicitly selected in the result. Stage only validated paths, with Git hooks and untrusted filters disabled for the publisher. Verify the resulting commit’s diff matches the selected paths. Use the runner’s configured Git identity and the result’s commit subject. A failed agent run leaves its edits local for inspection or retry.
- Look up any open PR by the same repository and head branch. For delivery, compare `HEAD` with the fetched remote issue branch, or with the fetched default branch if the issue branch is new. Push eligible commits using an explicit `HEAD:refs/heads/agent/issue-N` refspec and a normal, non-force push. Recheck the PR after a push and before opening one. A retry can open a missing PR for an already-pushed branch that is ahead of default. If a push is rejected because the remote moved, preserve the worktree and fail with the reason.
- Update GitHub using the following outcomes. An issue comment is the durable status message. For PR-triggered work, post the answer, question or failure in the PR too. A successful revision’s PR update comment serves that purpose.

| Outcome | GitHub action |
| --- | --- |
| Valid `done` with deliverable commits and no open PR | Push if needed. Create one PR against the repository default branch using the issue title and a body starting with `Closes #N`, followed by the summary and decisions. Set `agent-pr` and comment with the PR link. |
| Valid `done` with commits pending delivery and an open PR | Push to the same branch and post the summary and decisions on the PR. Set `agent-pr` and link the updated PR on the issue. |
| Valid `done` without commits to deliver, with an open PR | Post the answer as a comment and set `agent-pr`. Leave the branch unchanged. |
| Valid `done` with no open PR and no branch commits ahead of default | Set `agent-failed` and explain that there is no commit to deliver. |
| Valid `needs_human` | Commit and push selected partial progress, if any. Comment with the question and any branch link, leave PR creation for a later successful run, and set `agent-needs-human`. |
| Timeout, invalid result, setup, commit, push or PR error | Set `agent-failed` and post a sanitized reason plus the local worktree or log locator. Report completed delivery steps if failure occurs after a push, and keep local progress. |

Finish by removing `agent-wip` and applying exactly one terminal label. If GitHub cannot accept a final label or comment, log the failed operation with enough identifiers for manual recovery and continue to the next issue. On requeue, look up the current branch and PR before any write so a partial delivery can be completed without duplicating branches or PRs. Retain the issue worktree through human review and merge.

## Acceptance checks

Use a fake Codex executable and controlled GitHub fixtures for failure cases, a temporary repository and remote for Git behavior, and a private disposable GitHub repository for one real end-to-end rehearsal.

1. Reinstall without duplicating cron entries or overwriting `config.json` or `repos`. A dry run identifies the same candidates and reports the model without changing Git or GitHub state. Overlapping ticks start at most one worker.
2. Queue an issue. Verify the transition `agent` → `agent-wip` → `agent-pr`, one persistent worktree, one pushed issue branch, one linked PR, and an unchanged main checkout. Confirm the schema result, JSONL log and test report are available.
3. Requeue using an issue comment plus `agent`, a PR discussion comment plus the PR label, and a qualifying inline review. Confirm the same branch and PR are used and all captured feedback reaches the prompt. Verify draft reviews, empty approvals, unauthorized reviewers and previously consumed review IDs do not trigger work. Verify feedback arriving after the snapshot is still eligible.
4. Exercise a comment-only follow-up and a blocked issue with partial progress. Confirm the answer adds no commit, the blocked run publishes only selected partial work, and a reply and requeue continue from the same directory.
5. Simulate timeout, malformed result, push rejection, PR creation failure, a crash leaving `agent-wip`, and remote divergence. Verify durable diagnostics, preservation of local edits and commits, manual recovery of a stale claim, and creation of a missing PR from a previously pushed branch.
6. Make staged and unstaged edits in the issue worktree and rerun. Verify that they are visible to the agent and that unrelated changes remain local. Verify that a configured setup link and an out-of-scope path cannot enter the commit.
7. Under the real cron identity, show that Codex can edit and test, that the tool process cannot read GitHub credentials or push, and that only the publisher can deliver the issue branch. Verify the worker timeout stops child processes before a new tick can start.
8. Merge a linked PR as a human. Confirm the issue closes, an eligible worktree and local branch are removed on the next tick, and a closed issue with unrecovered local work is logged and retained.
9. With the fake Codex executable, verify that both initial and follow-up runs receive `--model` with the exact configured ID, and that changing the ID takes effect on the next invocation. Verify that missing or invalid model configuration fails before any issue is claimed or Codex is launched.

## Deliberate departures from upstream

- The runner creates commits from an explicit path list to keep Codex inside its normal sandbox. This adds two fields to the four-field source result. An invalid or interrupted run keeps uncommitted changes local for retry. The runner uses a wall-clock timeout instead of a turn count.
- The article promises that a maintainer’s uncommitted edits survive. The script’s `reset --hard` and forced closed-issue cleanup conflict with that promise. This design retains dirty worktrees, blocks on divergence, and defers unsafe cleanup.
- The specification tightens eligibility and bookkeeping with same-repository PR heads, a verified reviewer write role, paginated results, and review IDs drawn from the dispatch snapshot. `--dry-run` uses read-only discovery, including for Git refs.
- The upstream EC2 dashboard is a separate consumer of runtime files. The runner provides local logs and the installed cron block. Dashboard integration and alternate PR-to-issue linking are outside this implementation.

Upstream baseline inspected on `main`: runner blob `efba5fea659595b184b7f4cd5974baab84b159c5`. CLI selection was checked against official documentation and local CLI help. The authenticated run and Linux sandbox behavior are implementation acceptance checks. [Upstream runner directory](https://github.com/JackLot/devbox/tree/main/agent-runner)
