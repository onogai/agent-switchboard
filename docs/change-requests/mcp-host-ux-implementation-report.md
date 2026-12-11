# MCP Host — UX & Usability, revision 1: implementation report

Status: implementation and static self-review complete; CI/real acceptance results not yet verified.

## Scope
- Manager: compact installed rows, effective status and contextual lifecycle/deployment actions, separate Activity, explicit immutable review and recovery of pending requests, dedicated uninstall flow with retained-state warning.
- Recipes: optional bounded display name/description/local icon; bundled pinned YouTube and Finance explicit create-only import, JSON and ordinary/advanced editing, ten-second polling. Installed presentation comes from committed snapshot (deferred candidate if not committed); older snapshots with no recipe association require explicit selection.
- Shared planner is byte-identical to MCP Host revision `7e709adeac58e8c248ffdc805a05ec0b53bb7856`; pin and bundle parity check updated.
- CLI: no speculative backend repair. CLI/Manager call the same service; recipe ID is independent from Registry target ID. Added actual wrapper/stdout/listing/Manager acceptance assertions plus unit/HTTP checks. The original reported local command failure has not been reproduced.
- Existing runtime/deployment executor, human approval checks, digest and Registry identities retained. No firewall, network policy or production deployment changes.

## Self-review before CI
- Corrected stale pending requests blocking future UI actions; added read-only decision-current flag to Manager/management views without changing approval predicates or internal journal shape.
- Readiness requires active/reachable runtime, committed open gate, enabled installation/source, running process and online catalog discovery; neither process liveness nor a historical discovery alone is enough.
- Explicit create-only imports prevent concurrent CLI changes from being overwritten. Unknown icons use local generic fallback.
- Review reads the exact request and digest, not a mutable recipe; prepare/decision errors refetch the journal before retry; closing never executes a request.
- Uninstalled retained rows are filtered from Installed only; diagnostics and historical operations are preserved. No new persistence, runtime frontend dependencies, or generic executor.
- Locale additions cover primary labels and status reasons; English fallback remains for remaining technical text.

## Targeted verification
- Model tests: readiness and negative conditions, contextual actions, pending/stale state and retained removal.
- Existing Manager/CLI and planner tests extended: shared state, occupied Registry ID, stale decisions, bounded metadata and plan neutrality.
- Browser smoke: built Manager with deterministic API fixtures, desktop and 390px viewport; install/import, collision/retry, approval and rejection, update selection, stop and uninstall. This is a rendered UI check, not a real provider call.
- Existing third-party-only harness extended: real pinned YouTube and Finance, public CLI wrapper and Manager recipe listing, Manager PIN/digest approval, distinct hosted targets, provider call, metadata snapshot independence, stop/start/restart, uninstall while stopped and retained identity. Existing ordinary YouTube source represented by a disabled fixture.
- No full infrastructure regression requested. No merge or production deployment.
- At report creation tests have not executed; final results must be appended after CI. Live third-party availability and real operator desktop/narrow acceptance are not yet established.

## First CI evidence (code commit `8198814a525c2209bb402ec11782421560404043`)
- Core and Manager CI: 377 tests passed, including CLI recipe-put with an occupied Registry source ID, Manager listing parity, create-only import, stale pending decision view, and metadata plan neutrality. [Run 48680784276](https://github.com/onogai/agent-switchboard/actions/runs/48680784276).
- Host CI: 15 unit tests passed (including metadata-neutral rendering). Image smoke was still running when recorded. [Run 48680778518](https://github.com/onogai/agent-switchboard-mcp-host/actions/runs/48680778518).
- Manager frontend: 50 tests and production build passed. Browser step failed before launching Chromium because ubuntu-latest resolved to Ubuntu 26.04, unsupported by Playwright 1.58.2. Pin the frontend runner to Ubuntu 24.04 and rerun. [Run 48680784251](https://github.com/onogai/agent-switchboard/actions/runs/48680784251).
- Third-party compatibility run already started for this code commit; preserve it rather than scheduling an identical deployment on every frontend-only revision. The existing private-only third-party workflow remains explicitly dispatchable on trusted Host feature branches. [Run 48680784289](https://github.com/onogai/agent-switchboard/actions/runs/48680784289).
