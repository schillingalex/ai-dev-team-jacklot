#!/usr/bin/env bash
# The publisher opens stdin/stdout/stderr. Only the result and worktree need writes.
set -euo pipefail
runner_dir=$(dirname "$(realpath "$0")")
codex=$(realpath "$(command -v codex)")
worktree=$RUNNER_WORKTREE
common=$(git -C "$RUNNER_SOURCE" rev-parse --path-format=absolute --git-common-dir)
profile=$AGENT_RUNNER_HOME/codex
result=$RUNNER_LOG/result.json
: >"$result"
mounts=()
for path in /usr /bin /sbin /lib /lib64 /etc/ssl /etc/pki /etc/hosts /etc/resolv.conf \
            /etc/nsswitch.conf /etc/passwd /etc/group /etc/ld.so.cache; do
    if [[ -e $path ]]; then mounts+=(--ro-bind "$path" "$path"); fi
done
if [[ $codex != /usr/* && $codex != /bin/* ]]; then
    # Native Codex launches sibling executables. Never expose the whole bin
    # directory, which may also contain the publisher's credential helpers.
    bin=$(dirname "$codex")
    package=$(dirname "$bin")
    for path in "$codex" "$bin/codex-code-mode-host" "$bin/codex-exec-server"; do
        [[ -x $path ]] || { echo "Missing Codex executable: $path" >&2; exit 1; }
        mounts+=(--ro-bind "$path" "$path")
    done
    for path in "$package/codex-package.json" "$package/codex-path/rg" "$package/codex-resources/bwrap"; do
        if [[ -f $path ]]; then mounts+=(--ro-bind "$path" "$path"); fi
    done
fi
jq -j '.links[] | ., "\u0000"' "$RUNNER_LOG/before.json" >"$RUNNER_LOG/mounts"
while IFS= read -r -d '' source; do
    mounts+=(--ro-bind "$source" "$source")
done <"$RUNNER_LOG/mounts"

# A private PID namespace tears down detached children too. The model client
# needs network access. Codex's workspace sandbox keeps tool commands offline.
exec timeout --kill-after=10s 3600s env -i PATH=/usr/local/bin:/usr/bin:/bin \
    HOME=/worker CODEX_HOME=/worker/.codex LANG=C.UTF-8 \
    bwrap --die-with-parent --unshare-user --unshare-pid --unshare-ipc --new-session \
    --proc /proc --dev /dev --tmpfs /tmp --dir /worker \
    "${mounts[@]}" --ro-bind "$common" "$common" \
    --bind "$worktree" "$worktree" --ro-bind "$worktree/.git" "$worktree/.git" \
    --bind "$profile" /worker/.codex --ro-bind "$runner_dir/result.schema.json" /schema.json \
    --bind "$result" /result.json --chdir "$worktree" -- \
    "$codex" --ask-for-approval never exec --model "$1" --effort "$2" --cd "$worktree" \
    --sandbox workspace-write --no-subagents --web-search disabled \
    --ignore-user-config --ignore-rules --ephemeral --json \
    --output-schema /schema.json --output-last-message /result.json -
