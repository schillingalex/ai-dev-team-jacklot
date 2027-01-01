# Deploy the GitHub issue runner on a Debian VPS

Run these blocks yourself in Bash, in order. Stop if a command fails. Use the same terminal for the runner steps. This targets [schillingalex/ai-dev-team-jacklot](https://github.com/schillingalex/ai-dev-team-jacklot) only.

## 1. Host checks and account

This walkthrough assumes Debian 12, a sudo-capable administrator and the [host prerequisites](README.md#prepare-the-host), including the pinned native Codex CLI. Verify that cron is running and Bubblewrap can create unprivileged user namespaces.

```bash
systemctl is-active cron
bwrap --unshare-user --unshare-pid --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 -- /bin/true
```

Connect to the VPS as the administrator and run the following once. The new user has its own home, a locked password and a normal Bash shell for local administration through sudo. Leave it out of sudo, Docker and other privileged groups. It needs no SSH key.

```bash
sudo adduser --disabled-password --comment "" --shell /bin/bash jacklot
sudo chmod 700 /home/jacklot
id jacklot
sudo -iu jacklot
```

Check that `id` shows the dedicated account and its own group. For future sessions connect to the VPS and run `sudo -iu jacklot`. Run the remaining commands as **jacklot**. Repeat this environment block when starting a new session.

```bash
id
pwd
umask 077
export PATH="/opt/codex/0.180.0/bin:$HOME/bin:/usr/local/bin:/usr/bin:/bin"
export AGENT_RUNNER_HOME="$HOME/.agent-runner"
repo=schillingalex/ai-dev-team-jacklot
checkout="$HOME/src/ai-dev-team-jacklot"
mkdir -p "$HOME/bin" "$HOME/src" "$AGENT_RUNNER_HOME"/{codex,logs,worktrees}
codex --version
ls -l /opt/codex/0.180.0/bin/{codex,codex-code-mode-host,codex-exec-server}
codex exec --help | grep -E -- '--effort|--model'
crontab -l
```

Expect `/home/jacklot`, `codex-cli 0.180.0`, three executable files and both flags. A standalone `codex` binary can report its version even when the workspace tool host is missing. “No crontab for jacklot” is expected before installation. If an existing cron entry is present, inspect it before proceeding.

## 2. Give the publisher access to this repository

In GitHub, [create a fine-grained token](https://github.com/settings/personal-access-tokens/new) with owner `schillingalex`, an expiration date, and **Only select repositories** → **ai-dev-team-jacklot**. Give **Contents**, **Issues** and **Pull requests** read and write access. Keep the automatic **Metadata** read permission. Protect `main` through the repository's branch rules where available. The runner pushes to `agent/issue-N` and leaves merging to you. [GitHub token permissions](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) · [Reviewer permission lookup](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user)

Enter the token at the hidden prompt only. Run the first block separately so pasted commands cannot become the token. Keep the token and Codex device codes out of chat. The token file lives in private runner state. The wrapper supplies it to the real GitHub CLI under both cron and interactive use. [GitHub CLI token guidance](https://cli.github.com/manual/gh_auth_login)

```bash
read -rsp 'Paste the GitHub token, then press Enter: ' jacklot_token
```

```bash
printf '\n'
test -n "$jacklot_token" && printf '%s\n' "$jacklot_token" > "$AGENT_RUNNER_HOME/github.token"
unset jacklot_token
chmod 600 "$AGENT_RUNNER_HOME/github.token"
cat > "$HOME/bin/gh" <<'GH_WRAPPER'
#!/bin/bash
set -eu
GH_TOKEN=$(cat "$HOME/.agent-runner/github.token")
export GH_TOKEN
exec /usr/bin/gh "$@"
GH_WRAPPER
chmod 700 "$HOME/bin/gh"
hash -r
command -v gh
gh api user --jq .login
gh repo view "$repo" --json nameWithOwner,visibility,defaultBranchRef,viewerPermission
gh api "repos/$repo/collaborators/schillingalex/permission" --jq .permission
```

Expect `/home/jacklot/bin/gh`, `schillingalex`, the private repo and `main`. Fix any authorization errors before cloning. The helper is scoped to this Linux account. Git uses a clean HTTPS URL so the worker's read-only Git metadata contains no access token.

```bash
git config --global credential.https://github.com.helper '!/home/jacklot/bin/gh auth git-credential'
git config --global user.name 'Jacklot Runner'
git config --global user.email "$(gh api user --jq '.id | tostring')+schillingalex@users.noreply.github.com"
git clone --branch main "https://github.com/$repo.git" "$checkout"
git -C "$checkout" log -1 --oneline
git -C "$checkout" ls-remote origin refs/heads/main
```

## 3. Sign in to Codex under jacklot

Use the dedicated profile below. The worker mounts it at `/worker/.codex`. In ChatGPT security settings enable device login if required. Follow the URL and enter the code in your own browser. Check the account and plan before running a task. [Headless sign-in](https://learn.chatgpt.com/docs/auth#login-on-headless-devices)

```bash
export CODEX_HOME="$AGENT_RUNNER_HOME/codex"
codex login --device-auth
codex login status
test -s "$CODEX_HOME/auth.json" && echo 'File-backed login present'
```

Check for ChatGPT login and the file-backed login message. Run `codex` from your home directory, type `/model` to see which models and reasoning levels your account offers, then use `/quit`. The selection there helps identify available options. The worker supplies its own command-line settings.

## 4. Set the model and reasoning effort

Start with `gpt-6.2-sol` and `medium` if listed for your account. The exact CLI syntax is `codex exec --model gpt-6.2-sol --effort medium`. The model ID is a single string without the effort. For harder work, choose `high` when supported. [Model picker and IDs](https://learn.chatgpt.com/docs/models#choose-a-model) · [Pinned CLI effort flag](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/conversation_options.rs)

The runner reads `model` and `reasoning_effort` from `~/.agent-runner/config.json` on each invocation. Valid efforts are `low`, `medium` and `high`. Omitting `reasoning_effort` selects `medium`. The worker passes both flags explicitly and ignores the interactive Codex configuration.

Use a separate copy of the reviewed commit to run the service. This lets you test changes in the watched repository and choose when to deploy each update. Inspect the commit before continuing.

```bash
git -C "$checkout" fetch origin main
revision=$(git -C "$checkout" rev-parse --verify 'origin/main^{commit}')
git -C "$checkout" show --stat --oneline "$revision"
runtime="$HOME/runner-$revision"
```

For a new installation, extract the runner and set the model and watched checkout. On subsequent deployments, use a fresh runtime directory for the new commit and keep your existing configuration.

```bash
set -o pipefail
mkdir "$runtime"
git -C "$checkout" archive "$revision" | tar -x -C "$runtime"
cd "$runtime"
```

```bash
cat > "$AGENT_RUNNER_HOME/config.json" <<'CONFIG'
{
  "model": "gpt-6.2-sol",
  "reasoning_effort": "medium"
}
CONFIG
printf '%s\n' "$checkout" > "$AGENT_RUNNER_HOME/repos"
```

Run the offline rehearsal from the extracted directory. It checks that existing model-only configurations default to `medium`, that Codex receives the chosen effort on follow-ups, and that invalid values stop the runner before it claims work.

```bash
python3 -m venv --without-pip .venv
bash -n agent-runner
bash -n worker.sh
.venv/bin/python tests/rehearsal.py
```

Wait for `Linux rehearsal passed`. This uses a temporary repository, test credentials and fake CLIs. The next step checks your actual configuration.

## 5. Queue one real documentation change

Keep cron off until you review the test. The next commands create the trigger label if missing, then preview work with the minimal cron environment. Check for an idle queue. This runner processes all eligible work, including qualifying reviews.

```bash
if ! gh api "repos/$repo/labels/agent" --silent; then
    gh label create agent --repo "$repo" --color 1D76DB --description 'Queue the issue runner'
fi
run_tick() {
    env -i HOME="$HOME" PATH="$PATH" AGENT_RUNNER_HOME="$AGENT_RUNNER_HOME" \
      "$runtime/agent-runner" "$@"
}
run_tick --dry-run
```

With the example configuration, expect `Dry run with model gpt-6.2-sol, effort medium` and an idle repository. If the label lookup fails with 404, creation is expected. Stop if creation fails. Run the next block once. It creates a real issue and labels it. The live run uses your signed-in Codex allowance and may open a PR.

```bash
issue_url=$(gh issue create --repo "$repo" --label agent \
  --title 'Document the five issue runner labels in the README' \
  --body 'Edit README.md only. Add a compact table showing agent, agent-wip, agent-pr, agent-needs-human and agent-failed, what each means and the next maintainer action. Mention which label the operator creates. Check the table against github.py and run git diff --check. Leave code and configuration alone.')
echo "$issue_url"
number=${issue_url##*/}
gh issue view "$number" --repo "$repo" --json number,title,labels
run_tick --dry-run
```

Verify that only your issue is queued, with branch `agent/issue-N`. Start the live run and wait for it to finish.

```bash
run_tick
gh issue view "$number" --repo "$repo" --comments
gh issue view "$number" --repo "$repo" --json state,labels
gh pr list --repo "$repo" --head "agent/issue-$number" --json number,url,headRefName
gh pr diff "agent/issue-$number" --repo "$repo"
```

Expect `agent-wip` during execution, then `agent-pr`, a PR link on the issue and a README-only diff. Review the PR on GitHub. For a revision, comment and add `agent` again, then repeat the dry run and live run. The runner ignores reviews by its own GitHub identity, which here is your personal account. Use explicit labels for your own follow-ups.

For `agent-needs-human`, answer in a comment and reapply `agent`. For `agent-failed`, use the log directory printed by the tick. Inspect `errors`, `stderr`, `runner.log`, `events.jsonl` and `result.json` privately. Check authentication, model availability and the selected effort. Correct the problem before requeueing. The worktree and any local commits are retained. For a stale `agent-wip`, verify the process stopped before removing that label and requeueing.

If the PR is satisfactory, merge it yourself on GitHub using a merge commit. Confirm the linked issue closed, then run `run_tick --dry-run` and `run_tick` to verify cleanup. Local edits or commits without a verified copy can defer removal.

## 6. Enable the schedule

Run the installer only when you want ongoing unattended execution. It preserves the preconfigured files and adds a marked 15-minute cron block for `jacklot`. Use the deployment copy for this step.

```bash
cd "$runtime"
./install.sh
crontab -l
"$HOME/bin/agent-runner" --dry-run
```

Confirm the cron entry includes `$HOME/bin` after the pinned Codex directory and points at the deployed runner. After the next quarter hour check `tail -n 30 ~/.agent-runner/cron.log`. To pause, use `crontab -e` as `jacklot` and remove only the block between the agent-runner markers. Reinstall from the deployment copy to resume.
