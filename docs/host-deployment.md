# MCP Host deployment (MVP)

**Initial functional rollout: standard Docker container isolation only.**
The additional LAN/peer traffic restrictions from the earlier brief are
deferred. Install only reviewed code you trust. No installer sudo or system
firewall changes; hosted MCPs may reach LAN, other reachable services and
Core/Manager. The dedicated bridge is not a directional security boundary.

## Local prerequisites

- Rootful local Linux Docker Engine, Compose v2, no Docker live-restore.
  Run as a non-root operator with Docker access. No sudo or special host
  firewall prerequisites.
- Reserved IPv4 subnet 10.253.240.0/28, bridge `sb-mcp-host` and network
  `switchboard-mcp-host`. If this overlaps an existing route/network,
  provisioning fails closed. IPv6 is disabled for this network/container.
- Public DNS defaults to 1.1.1.1/9.9.9.9. Network access is governed by
  normal Docker networking and the operator's existing host/network policy.

## Pinned image and physical lifecycle

The separate Host repository is currently private and its release image
has not been published. Build the exact Core-pinned revision from a trusted
local checkout (the checkout may be on another branch as long as it contains
the pinned commit):

```sh
./switchboard host build /absolute/path/to/agent-switchboard-mcp-host
./switchboard install
./switchboard host status
```

The build archives the exact commit, not the working tree, and checks the
byte-identical recipe planner before running Docker build. The image tag
contains the commit; the Installer verifies the revision label and exact
local immutable image ID before starting the container. A release must pin
its published image digest; no release registry publication is done by
this development branch. No GitHub token is passed to the Host build or
runtime. Missing image or unsupported Docker topology leaves Core/Manager usable
and Host unavailable, with a diagnostic.

```sh
./switchboard host stop
./switchboard host start
./switchboard host status
./switchboard host manage runtime-status
./switchboard host manage lifecycle enable
```

Physical start/stop/status and logical runtime activation are deliberately
separate. Repeating explicit `host start` is a no-op if the current running
container matches the verified image, topology and recorded Docker
container ID/start time. Otherwise the Installer stops and reconciles it.
Ordinary Core `up` still fences/stops Host before changing trusted peers.
State root layout:

- `core/`: existing trusted Core/Manager bind mount including operation
  journal and the Installer's last physical observation.
- `mcp-host/`: Host-only app directories, dependencies, state and logs.
- `host-container.json`: Installer-owned desired physical lifecycle,
  outside the writable Host tree. Fresh intent defaults to running.
- `host-installer.lock`: serialize physical lifecycle operations.

The normal Core Compose up targets Core and Manager only. Host is a
profile-scoped, separately mounted infrastructure service. The Installer
creates it stopped, attaches the owned trusted Core/Manager containers to
the dedicated network, verifies container/image/network contracts,
and only then starts the verified ID. No Docker socket, Core state, secrets
or published ports in the Host. No Docker privileges in application containers.

## Reboot and daemon restart

The chosen fail-closed MVP design uses `restart: "no"`, not a root systemd
unit executing a mutable checkout. Docker live-restore is unsupported.
After a daemon/VM reboot or physical crash the Host does not autonomously
start. Core/Manager retain their ordinary restart behavior.

- For desired running Host: use `./switchboard up` or
  `./switchboard host start` after the Docker daemon is available.
- For deliberately stopped Host: `./switchboard up` preserves that choice;
  only an explicit `host start` changes it.
- Every managed physical start begins passive, even if the previous runtime
  was active. Installer verifies passive startup and writes a new trusted
  boot observation, including the inspected container ID/start timestamp.
  Physical fencing closes owned gates and advances the Registry deployment
  fence generation in one transaction, even for already closed gates. This
  invalidates stale catalog publication or gate opening from the previous
  boot without rewriting committed markers. The existing Gateway worker fences old admissions,
  recovers interrupted work by Registry marker, selects authoritative
  versions and restores persistent logical activation intent before opening
  eligible gates. No dependency replay and no second worker.
- Manager shows last confirmed physical stop separately from unreachable
  runtime. Only a trusted local observation can confirm the stop.

This is deliberately not automatic Host startup after reboot. It trades a
local reconciliation command to preserve the managed boot observation and
recovery protocol. Automatic restart redesign is deferred. Real Docker daemon restart tests are mandatory before acceptance; do not
infer them from the Compose restart policy. Full VM reboot testing is outside
MVP acceptance scope (2026-12-10). Boot safety behavior is unchanged.

## Network trust boundary

The Installer manages only Docker resources and reads local routes to detect
subnet conflicts. It does not configure or verify host iptables or sysctl
settings. There are no published Host ports, Docker socket or Core state
mounts in the Host; it runs non-root with all capabilities dropped. Core
and Manager share a dedicated bridge with Host. Traffic initiated by hosted
code toward peers or LAN is not blocked by Switchboard. Hosted MCPs share
one container, so this is not a sandbox for malicious code.

## Integration tests

`tests/integration/host_deployment.py` is the complementary real two-repo
integration harness for a trusted disposable Lima VM and a local checkout
containing the pinned private Host source. It must not be run automatically
on the home runner from public PR code. Run from the trusted branch checkout
with the documented explicit opt-in.

### Disposable Lima runner contract

The existing `lima-switchboard-test` VM is exclusively for tests. The
operator stops the runner before manual experiments and resumes it when
ready to discard them. Both self-hosted deployment integration workflows
run `tests/integration/reset_docker.py` before their existing preflight.
It requires explicit opt-in, the exact VM hostname, and a local rootful
Docker socket. It removes all containers, volumes, user-defined networks
retaining image/build caches,
host files, credentials and AppArmor profiles. Test state in host bind
mounts is not deleted. Never register the same runner label on a retained
or production VM. The existing test cleanup assertions remain in place;
a subsequent run automatically clears leftovers from a failed run.

For the private development repository, the MCP Host deployment integration
workflow can run on the trusted dedicated self-hosted runner. Configure the
runner user's GitHub App read-only credential helper once (see
[shared helper setup](https://github.com/onogai/agent-switchboard-shared/blob/main/tools/github-credential.md)).
The workflow fetches only the pinned Host revision into a temporary checkout,
verifies the commit and planner, and removes that checkout afterward. No
per-repository Actions token or App key in the build/runtime is needed.
Do not expose a runner holding this key to public or untrusted workflows.

Local run (in a dedicated disposable Linux VM, from the trusted Core branch):

```sh
SWITCHBOARD_TEST_HOST_DEPLOYMENT_DOCKER=1 python3 tests/integration/host_deployment.py \\
  --host-checkout /absolute/path/to/agent-switchboard-mcp-host
```

Add `--restart-docker` only in that dedicated VM to exercise daemon restart
and both physical intents. This test provisions the real pinned image and
Core/Manager, uses local digest approval and real private Gateway MCP calls,
checks state/grants across update and physical restart, and cleans up the
owned disposable project.

- Pre-seeded fixtures cover lifecycle, deferred update, failed cutover and rollback.
- Pinned [public Git fixture](https://github.com/onogai/agent-switchboard-shared/tree/test/mcp-host-git-fixture)
  covers actual checkout, isolated Python dependencies, HTTP/stdio, failed preparation,
  update and reinstall through the normal approved pipeline.
- Test-only worker exits inside the real SQLite commit transaction and after
  commit before gate opening with an incompatible candidate. Normal Gateway
  startup restores the authoritative version without rebuilding it; the new
  contract requires ordinary review only after commit.
- Live Manager HTTP PIN/CSRF/digest approval. Frontend contract tests/build run
  separately on UI or Manager API changes; no browser in deployment integration.
- Real Git update call probes report elapsed update time and last-old to
  first-new interval; Docker stats report three samples for each runtime mode.
- Dedicated CI exercises Docker daemon restart with active and stopped intents.
- Separate third-party compatibility workflow installs the pinned YouTube
  and Maverick recipes and calls one representative read-only tool each.
  External provider failures are reported separately from the deterministic suite.

Dependency preparation uses version-local disk-backed uv/npm caches so large dependency sets do not exhaust the RAM-backed `/tmp`. The build caches are removed after preparation; the runtime tmpfs limit is unchanged.
