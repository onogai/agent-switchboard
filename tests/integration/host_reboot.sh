#!/usr/bin/env bash
# Run from macOS, after all CI jobs have finished. Only the dedicated test VM.
set -euo pipefail
instance="${1:-switchboard-test}"
revision="${2:-feat/mcp-host-integration}"
guest() { limactl shell "$instance" -- "$@"; }
[[ "$(guest hostname)" == lima-switchboard-test ]] || { echo "Wrong VM" >&2; exit 1; }
# Disable auto-start across the two VM boots. Never interrupt a running job.
unit="$(guest bash -lc 'systemctl list-unit-files --type=service --no-legend "actions.runner.*.service" | awk "{print \\$1}"')"
[[ "$unit" == actions.runner.*.service && "$unit" != *$'\n'* ]] || { echo "Expected exactly one runner service" >&2; exit 1; }
if guest pgrep -x Runner.Worker >/dev/null; then
  echo "Runner job active; run after CI completes" >&2
  exit 1
fi
# The normal dedicated runner service is enabled and running.
guest systemctl is-enabled "$unit" >/dev/null
guest systemctl is-active "$unit" >/dev/null
guest sudo -n systemctl disable --now "$unit"
workspace=""
phase() {
  guest env SWITCHBOARD_TEST_HOST_DEPLOYMENT_DOCKER=1 python3 \
    "$workspace/core/tests/integration/host_reboot.py" "$1" --workspace "$workspace"
}
finish() {
  result=$?
  trap - EXIT
  if [[ -n "$workspace" ]]; then
    phase cleanup || result=1
    if [[ "$result" == 0 ]]; then
      guest rm -rf -- "$workspace"
    else
      echo "Reboot evidence retained in $workspace" >&2
    fi
  fi
  guest sudo -n systemctl enable --now "$unit" || result=1
  exit "$result"
}
trap finish EXIT
workspace="$(guest bash -lc 'mktemp -d "$HOME/sb-host-reboot.XXXXXX"')"
guest git clone --quiet https://github.com/onogai/agent-switchboard.git "$workspace/core"
guest git -C "$workspace/core" checkout --detach "$revision" || {
  guest git -C "$workspace/core" checkout --detach "origin/$revision"
}
guest git -C "$workspace/core" submodule update --init --recursive
host_revision="$(guest bash -lc 'cd "$1"; python3 -c "from installer.host_contract import HOST_REVISION; print(HOST_REVISION)"' _ "$workspace/core")"
guest git clone --quiet https://github.com/onogai/agent-switchboard-mcp-host.git "$workspace/host"
guest git -C "$workspace/host" checkout --detach "$host_revision"
guest env SWITCHBOARD_TEST_RESET_DOCKER=1 python3 "$workspace/core/tests/integration/reset_docker.py"
phase prepare
limactl stop "$instance"
limactl start "$instance"
phase active-boot
limactl stop "$instance"
limactl start "$instance"
phase stopped-boot
