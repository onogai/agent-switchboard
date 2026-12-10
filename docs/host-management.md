# MCP Host management and approval (MVP)

All three request producers use `gateway/host_management.py` and the same
trusted SQLite journal. Only the Gateway worker drives the runtime; Manager
and CLI never run an executor. The Host's backend is not an approval endpoint.

## Manager

The built-in **MCP Host** page has Installed and Recipes views. It ships with
the trusted Manager frontend, not the generic add-on iframe. Recipes are
validated using the pinned planner. JSON import/export uses the recipe editor.
Installed shows the current Git commit, fixed Registry endpoint, operator
intent, deployment gate, observed process status and last discovery separately.
Logs and plans are rendered as text, not third-party HTML.

Prepare a request, inspect its complete immutable snapshot, review warnings
and approve or reject it. PIN-off remote decisions are refused. CSRF is
required for mutations. Decisions are bound to the exact digest and current
PIN version; a short admin database transaction serializes the decision
with PIN changes. A request reserves its stable identity and exact endpoint
before review; an unused/rejected reservation stays gated and inert.

## Control MCP

Normal Registry review/grants apply to the following tools (no approval tool):
`host_recipes`, `host_recipe_put`, `host_recipe_delete`, `host_installed`,
`host_inspect_installation`, `host_operations`, `host_operation`,
`host_request`, `host_runtime_status`, `host_lifecycle`, `host_logs`.
Creating an install/update/uninstall request does not execute it.

## Trusted local CLI

Use the selected running Core, not the Host container. For example:

```sh
./switchboard host manage runtime-status
./switchboard host manage lifecycle enable
./switchboard host manage recipe-put example < recipe.json
./switchboard host manage request install example --recipe example
./switchboard host manage inspect OPERATION_ID
./switchboard host manage approve OPERATION_ID --digest REVIEWED_DIGEST
./switchboard host manage operations
./switchboard host manage installed
./switchboard host manage lifecycle stop example
./switchboard host manage logs example
```

The exact digest is mandatory for approval/rejection. This local channel
requires access to Docker exec in the selected trusted Core; it has no
remote equivalent, and no dependency on Manager PIN configuration.

## Runtime lifecycle

Global enable/disable and per-installation start/stop/restart are durable
lifecycle requests in the same journal. They do not need code-install
approval; access still follows normal Manager session/CSRF or explicit MCP
tool grants. The response is queued, not a claim that the transition completed.
The worker owns desired-state changes, gates, draining and verification.
A queued global disable immediately rejects new install/update requests or
approvals and prevents new deployment claims; during dependency preparation
the worker cooperatively applies disable rather than waiting for the build.
Other lifecycle actions serialize with deployment cutover. A queued
individual stop is handled after in-progress preparation and before cutover.
Stop/disable close relevant Registry gates first; reactivation verifies
authoritative versions and catalog before admitting calls. Explicit start
resumes an approved deferred candidate. Interrupted dependency work is not
replayed. An interrupted restart is reconciled without repeating the restart.

Runtime intent, actual phase, process liveness, gate and last discovery are
distinct. Unreachable is not a confirmed physical container stop. Physical
container start/stop/status and reboot/firewall enforcement belong to the
Installer increment. No production deployment until that boundary and
cross-repository integration tests have been verified.
