# Actual VM reboot acceptance

- Run only after CI jobs finish, from macOS with `limactl` access to the dedicated Lima VM and its existing read-only GitHub credential helper.
- One command from the Core checkout: `bash tests/integration/host_reboot.sh switchboard-test COMMIT_SHA` (use the actual Lima instance name; hostname must be `lima-switchboard-test`).
- The driver requires the normal enabled/active runner and no active job; disables its service across both boots, uses a disposable state root, verifies changing Linux boot IDs, tests actual retained active and intentionally stopped Host, and restores the runner service.
- Host must not auto-start before trusted reconciliation. Restore disposable bridge prerequisites after checking the stopped container, then verify actual MCP calls, firewall, grants and data.
- On failure retain the workspace for diagnostics; never reuse it as a production installation. No reboot from inside a GitHub Actions job.
