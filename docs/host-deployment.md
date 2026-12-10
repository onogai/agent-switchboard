# MCP Host deployment (MVP)

**Implementation in progress. Do not deploy this branch to production.**
See the independent Host revision 5 brief and the implementation report
before accepting its security boundary.

## Local prerequisites

- Rootful local Linux Docker Engine, Compose v2, no Docker live-restore.
  Run the Installer inside the Linux VM when using Lima; a remote Docker
  socket on macOS cannot enforce the daemon host's firewall.
- A non-root operator with Docker access and noninteractive host firewall
  privileges (`sudo -n` for iptables). Enable kernel module
  `br_netfilter` and
  `net.bridge.bridge-nf-call-iptables=1`. The Installer checks prerequisites
  and never changes global firewall/sysctl defaults.
- Docker iptables backend with a DOCKER-USER hook. The Installer inserts
  its own jump first in FORWARD, including when Tailscale precedes Docker.
  Same-bridge forwarding must be verified by actual traffic tests.
- Reserved IPv4 subnet 172.31.240.0/28, bridge `sb-mcp-host` and network
  `switchboard-mcp-host`. If this overlaps an existing route/network,
  provisioning fails closed. IPv6 is disabled for this network/container.
- Public HTTP(S) and explicitly configured public DNS 1.1.1.1/9.9.9.9.
  Other outbound ports are not supported in this MVP. Public-numbered local routed prefixes
  are snapshotted at reconciliation; new private add-on networks are already
  covered by the fixed private ranges. Re-run local reconciliation if routing
  or firewall configuration changes. Do not use a privileged firewall reload
  that removes the owned rules while Host is running.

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
runtime. Missing image or unsupported firewall leaves Core/Manager usable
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
container matches the verified image, topology, firewall and recorded Docker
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
the dedicated network, verifies container/image/network/firewall contracts,
and only then starts the verified ID. No Docker socket, Core state, secrets
or published ports in the Host. No Docker privileges in application containers.

## Reboot and daemon restart

The chosen fail-closed MVP design uses `restart: "no"`, not a root systemd
unit executing a mutable checkout. Docker live-restore is unsupported.
After a daemon/VM reboot or physical crash the Host does not autonomously
start. Core/Manager retain their ordinary restart behavior.

- For desired running Host: use `./switchboard up` or
  `./switchboard host start` after the trusted Linux firewall is available.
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
local reconciliation command for an enforceable fail-closed boundary, as
permitted by revision 5. Real Docker daemon restart tests are mandatory before acceptance; do not
infer them from the Compose restart policy. Full VM reboot testing is outside
MVP acceptance scope (2026-12-10). Boot safety behavior is unchanged.

## Firewall ownership

Installer owns `SB-MCP-HOST-FWD` at the head of FORWARD,
`SB-MCP-HOST-IN` in INPUT. The fixed Host IP is 172.31.240.2;
trusted peer IPs are .3 and .4. Only peer-initiated TCP management (8099)
and reserved MCP ports (8100–8999) and corresponding established replies
are permitted on the bridge. Host-initiated private/host/published/DNAT
access is dropped. Routed public HTTP(S) and controlled DNS are allowed;
unrelated traffic returns to existing policies. No flushing of Docker
chains, moving foreign rules or modifying global firewall policies.

Rule ordering, exact owned rules, topology, rootful Docker, disabled
live-restore, container settings and pinned image must verify before start.
If enforcement cannot be verified, Host stays stopped. `host status` and
`doctor` stop an owned running Host whose enforcement fails verification.
This is not a continuous defense against a trusted root operator changing
firewall policy or Docker configuration outside Installer.

## Integration tests

`tests/integration/host_firewall.py` runs real traffic checks on a
disposable Docker daemon, including same-bridge, private add-on, host and
published ports, allowed inbound, public HTTPS, missing rules and recreation.
The public Core PR workflow uses GitHub-hosted runners only. The test image
is a small fixture, not the actual private MCP Host image. Never run on a
production Docker daemon.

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
and the two owned MCP Host firewall chains, retaining image/build caches,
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
- Separate third-party compatibility workflow installs the pinned Coches,
  YouTube and Maverick recipes and calls one representative read-only tool each.
  External provider failures are reported separately from the deterministic suite.

Dependency preparation uses version-local disk-backed uv/npm caches so large dependency sets do not exhaust the RAM-backed `/tmp`. The build caches are removed after preparation; the runtime tmpfs limit is unchanged.
