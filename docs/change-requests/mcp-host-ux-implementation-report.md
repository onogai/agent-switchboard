# MCP Host — UX & Usability, revision 1: implementation report

Status: implementation and static self-review complete; all targeted CI checks passed. Manual production acceptance remains pending.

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

## Follow-up CI and failure analysis
- Core/Manager repeat passed: [run 48681133138](https://github.com/onogai/agent-switchboard/actions/runs/48681133138).
- Frontend, including browser smoke on desktop and narrow viewport, passed on Ubuntu 24.04: [run 48681132859](https://github.com/onogai/agent-switchboard/actions/runs/48681132859).
- Host unit and Docker image smoke passed: [run 48680778518](https://github.com/onogai/agent-switchboard-mcp-host/actions/runs/48680778518).
- Live third-party run installed and discovered both YouTube2 and Finance2, verified CLI/Manager listing parity, executed real representative tool calls, completed stop/start/restart and uninstalled both while preserving identity. The final ordinary YouTube assertion compared a masked Manager API URL against the raw fixture URL. Registry._public_source deliberately redacts HTTP paths. The test is corrected to assert the masked API representation and independently compare exact fixture URL, enabled state, revision, kind and auth type before/after. No product code change. The targeted suite is triggered on this trusted feature branch only for relevant paths; no full infrastructure regression.

## Final CI evidence
- [Third-party repeat 48681896765](https://github.com/onogai/agent-switchboard/actions/runs/48681896765): success on `7d881836`. Exact pinned planner and bundled recipe parity verified. Real YouTube and Finance install, discovery, tool calls, lifecycle and stopped uninstall passed. The ordinary YouTube source retained its exact endpoint, enabled state and revision; disposable Docker cleanup passed.
- Final change after successful frontend/Core checks was limited to the integration test, its targeted workflow and documentation. No full infrastructure regression was run. Separate independent code review was not performed; user approved merge after CI. Manual CLI/UI production acceptance remains pending.
