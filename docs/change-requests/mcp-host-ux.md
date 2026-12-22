# MCP Host — UX & Usability

Implementation brief, revision 1 — 2026-12-10

## Goal

Turn the functional MVP into a polished, predictable Manager experience suitable for daily use and real operator testing. Preserve the existing deployment engine, immutable approval, stable Registry identities, and shared UI/CLI/MCP management service. Reuse existing Manager MUI components and visual conventions; no new UI framework, deployment engine, firewall, or infrastructure redesign.

## R1 — Installed MCPs

- Default to a compact installed list with icon, display name, installation ID (secondary if different), one primary effective status and contextual actions.
- Derive status from the existing runtime, lifecycle requests, operation status, installation intent, process observation, Registry source policy and gate. Distinguish running/ready, stopped, starting/installing/updating/removing, disabled, waiting for activation, and unavailable/failed as appropriate. Never show ready merely because the process is running or a previous discovery succeeded.
- Show a clear reason if unavailable or blocked; expose raw gate/process/Registry details, full commit, endpoint, logs and operation history on demand. Do not lose diagnostic information.
- Contextual Start/Stop, Restart, Update, Uninstall; suppress or disable redundant/inapplicable actions, including global Enable when active and Disable when passive. Show pending state and relevant errors next to the initiating action.
- Compact runtime header with one useful status/action; move historical lifecycle and deployment requests to a secondary Activity/history view. Keep outstanding requests discoverable and actionable.

## R2 — Install, update and uninstall flows

- Primary Install MCP action opens recipe selection, with name/icon/description/repository and default installation ID derived from recipe ID. Permit editing the ID; distinguish a recipe ID from an installation/Registry source ID. A collision with an existing add-on/source must produce an actionable message and allow retry with a different ID; never overwrite another source.
- Install directly from a recipe card/row as well. Choose a recipe and target, then review and confirm the exact immutable plan through the existing request and approval API. A concise dialog shows the action, target, repository, pinned revision, material security/dependency/migration warnings and consequences. Technical plan, digest and raw JSON remain available in an expandable section.
- Row Update opens the relevant update flow for that row, with the current recipe/version visible and sensible selection/defaults. No hidden form or silent selection of a different version.
- Row Uninstall opens a dedicated confirmation dialog immediately. No separate generic Prepare form. Explain that uninstall retains persistent data, Registry identity, contracts and grants under the current contract. Do not label it as full data deletion or add destructive purge functionality here.
- Preserve exact digest approval, PIN/CSRF checks and the human decision boundary. Closing an unapproved dialog must not execute it; avoid accumulating unnecessary pending requests, and provide recovery/rejection for an existing pending request. Never silently approve after changing inputs or retry an already submitted operation.
- Display progress, final result and errors from the journal, including failed/deferred requests and blocked gates. Uninstalled items disappear from the installed list after completion; retained history remains accessible. Explain any currently unsupported lifecycle transition rather than leaving a dead button.

## R3 — Recipes and presentation metadata

- Present saved recipes as a useful catalog, with direct Install/Edit/Delete actions and clear feedback. Separate ordinary fields from advanced execution details. Preserve JSON import/export and exact existing recipe execution fields, with clear validation errors and a practical example/template.
- Extend recipes with optional display name, short description and icon. Use a simple bounded presentation format (proposed: local icon identifier or emoji, with generic fallback); no arbitrary HTML, remote executable assets, or automatic remote icon fetching. Metadata must never influence commands, environment, paths, authorization, or tool contracts.
- Existing recipes without metadata remain valid and show sensible fallback names/icons. Display installed metadata from the committed recipe snapshot or an explicitly defined stable association; do not infer it from installation ID or mutate installed execution state when editing a saved recipe.
- Current shared recipe validator rejects unknown fields. Implement a compatible, minimal metadata contract, preserving exact planner/Host execution semantics and immutable snapshots. If shared validator changes, keep the two planner copies byte-identical and update Host pin in the usual coordinated way. Avoid new persistence layers.
- Add metadata to the tested YouTube and Finance recipes. Decide whether to seed/import bundled recipes automatically or retain explicit import in this iteration; do not silently overwrite operator-edited recipes. Prefer a simple one-click import of the two known recipes if available without additional infrastructure.

## R4 — CLI/UI correctness and synchronization

- Investigate reported recipe-put problem before labeling it a backend defect. The CLI and Manager use the same service; recipe IDs are independent of Registry installation IDs. Verify actual exit status/stdout, shared persistent state and recipe listing, then reproduce through Manager. Fix the confirmed cause, not a guessed collision.
- Recipe changes from CLI or MCP become visible in Manager without a full reload (bounded polling or existing refetch-on-focus/invalidation convention). Installation/lifecycle/operation states refresh coherently.
- Verify reported uninstall issue end-to-end: current button only fills a separate form. Fix interaction as R2; diagnose any actual execution failures separately. Keep the existing backend contract unless a reproduced defect warrants a minimal change.
- Show loading, empty, unavailable, validation, mutation and final-result states. Prevent double submission; retain useful context when requests fail.

## Acceptance

1. An operator can import/select a known recipe, accept or edit a suggested target ID, review and install it without using the CLI or manually reading JSON. An occupied ID is explained and can be changed.
2. Install both pinned YouTube and Finance recipes, show actual progress and final ready/unavailable state, and make one representative MCP call for each. Existing YouTube add-on remains untouched (use a distinct hosted ID).
3. Stop/start/restart, update and uninstall are discoverable contextual actions; no redundant controls. Uninstall a stopped test installation through its row confirmation; verify actual removal from the installed list and retained-state semantics.
4. Approval remains explicitly human, bound to the exact snapshot and digest, with technical details and material warnings available. Rejected/failed/deferred requests have clear UI feedback and history.
5. CLI recipe-put followed by CLI listing and Manager display demonstrates the same data. Legacy recipes still work; metadata has safe defaults; YouTube and Finance icons render without remote asset dependencies.
6. Reuse Manager components and styling, including responsive layout and theme. Check actual rendered UI interactively at desktop and narrow widths, not just HTTP APIs. Run targeted UI/build and relevant contract tests; no new broad integration suite for cosmetic changes. Report the two real operator workflows and any unresolved limitations.

## Out of scope

Firewall/network isolation redesign, packaging/distribution, new provider integrations, full data purge, new deployment abstractions and unrelated Manager redesign. This brief is a proposal for product-owner approval; production code is unchanged.
