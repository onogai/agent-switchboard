#!/usr/bin/env bash
# Configurable fresh composition example; no secrets or alternate deploy logic.
# Edit the selections below for your deployment. For retained state, use:
#   ./scripts/install-full.sh --retained-addons
set -euo pipefail
cd "$(dirname "$0")/.."

git_prefix="${SWITCHBOARD_GIT_PREFIX:-https://github.com/onogai}"
args=()
if [[ -n "${SWITCHBOARD_STATE_ROOT:-}" ]]; then
  args+=(--state-root "$SWITCHBOARD_STATE_ROOT")
fi

if [[ $# == 1 && $1 == --retained-addons ]]; then
  exec ./switchboard "${args[@]}" install --retained-addons
fi
if [[ $# != 0 ]]; then
  echo "Usage: $0 [--retained-addons]" >&2
  exit 2
fi

# Each selection is REPOSITORY REF NAME. Keep existing instance names stable.
native_ref=main
tasks_ref=main
exec ./switchboard "${args[@]}" install \
  --addon "$git_prefix/agent-switchboard-amazon.git" "$native_ref" amazon \
  --addon "$git_prefix/agent-switchboard-chollometro.git" "$native_ref" chollometro \
  --addon "$git_prefix/agent-switchboard-knowledge.git" "$native_ref" knowledge \
  --addon "$git_prefix/agent-switchboard-rss.git" "$native_ref" rss \
  --addon "$git_prefix/agent-switchboard-telegram.git" "$native_ref" telegram \
  --addon "$git_prefix/agent-switchboard-wallapop.git" "$native_ref" wallapop \
  --addon "$git_prefix/yt-dlp-mcp.git" "$native_ref" youtube \
  --addon "$git_prefix/agent-switchboard-tasks.git" "$tasks_ref" tasks
