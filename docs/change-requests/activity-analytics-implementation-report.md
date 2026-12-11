# Activity — MCP Analytics & UX Rework, revision 1 — implementation report

Date: 2026-12-11. Branch: `feat/activity-analytics`. Status: implementation complete; all three focused validation runs passed, including the final screenshot-driven UI corrections. Ready for independent code review. Independent code review, merge and deployment are separate gates.

## Scope and implementation plan

Approved brief: [revision 1](activity-analytics.md) (`43512b74`); [approved architecture review](activity-analytics-review.md) (`8a6277d`), including N1–N5.

1. Establish a common observation scope and precise metric contracts, independent of recording and legacy semantics.
2. Implement three read responsibilities (aggregated analytics, valid correlation groups, paginated calls) and a small Manager-only HTTP adapter.
3. Build separate view components and shared Calls, filters, formatting and navigation; drill down without treating a correlation as a Job.
4. Self-review before CI, then validate SQLite semantics, protected Manager endpoints, legacy contracts, frontend model/build, browser flows and a representative retained-volume benchmark.

## Delivered changes and commits

- [`5b99cbd2`](https://github.com/onogai/agent-switchboard/commit/5b99cbd212ea5059ba57a07de68e5d72f7e3f08a): product implementation, test scripts and benchmark.
- [`8c4b32cc`](https://github.com/onogai/agent-switchboard/commit/8c4b32ccc26f64ad0c253141d41660755233e04c): targeted CI only.
- [`847746a4`](https://github.com/onogai/agent-switchboard/commit/847746a4ff99720552dfaa99526a0bddeee6ef4a): corrected browser fixture (separate realistic visual data and 52-source pagination scenario).
- [`58504571`](https://github.com/onogai/agent-switchboard/commit/5850457161d72c5384290a84b54526588a1770a6): screenshot-driven chart zero-height fix with a browser geometry assertion, narrower-screen Calls column readability, and a compact response-volume summary.

Backend: `gateway/activity_reads.py` contains ObservationScope, Page, shared outcome/response SQL and dedicated analytics/executions/calls methods; `gateway/activity_admin.py` owns validation, off-thread dispatch, lightweight current Registry labels and safe HTTP errors. Three GET endpoints under `/admin/api/gateway/activity/{analytics,executions,calls}` use the existing Manager guard. The original Activity recorder, legacy HTTP/MCP read behavior, source today summaries, database schema, indexes and retention are unchanged. No Tasks or Telegram changes.

Frontend: `admin_ui/src/activity/{Analytics,Executions,Calls}.tsx` are independent presentations; `Controls.tsx` contains shared filters, outcomes, pagination and observation explanations; `contracts.ts`, `model.ts` and `format.ts` define DTOs, filter/sort state and display formatting. `GatewayActivity.tsx` owns navigation, drilldown stack and scoped dialogs; `adminApi.ts` provides typed transport. Execution details reuse Calls with ascending start/id order and fixed correlation scope. Existing MUI theme/design tokens and locale fallback conventions are used. No new runtime dependency, service, chart library, tracing framework or global store.

## Semantic decisions and self-review

- Counts describe observed Registry calls, not proof of upstream invocations; profile is a Registry profile, not a person. Error rate counts errors over all observed outcomes, cancellations separately. P95 nearest rank uses all recorded durations. Unknown outcomes and categories have explicit safe fallbacks; known response zeros and NULL observations are distinguished.
- One half-open UTC window and WAL read transaction per response. SQL performs grouping, ranks, sorts and paging over all matching observations; no raw-history aggregation in JS. UTC buckets clipped at edges, local timestamps include offset. Current labels decorate IDs only; historical or unregistered identities remain visible. Distinct tool/profile/source options are capped at 1000 per category, with selected values retained and a truncation note.
- Correlation ID is optional, reusable metadata, never trusted tracing or Tasks Job status. Valid lowercase 32-hex tags only in groups/coverage; untagged/invalid rows remain in Calls. Detail reflects the selected period/filters with a clear-filter action.
- Global filters exclude view-specific status and correlation state; drilldowns preserve originating sort/page/filter on in-app Back. Calls pages explicitly use 50 (server 1–200, offset cap 100000). Legacy defaults unchanged. Views use rolling windows across requests, not a frozen export.
- Self-review corrected the chronological detail's misleading status controls, scoped-dialog navigation losing period/profile, unsafe unknown error display, unavailable DB error classification (RegistryError subclasses ValueError), and inefficient period-wide correlation-detail option scans. Page-level tool labels avoid full Registry contracts. The isolated correlation detail improved from approximately 447 ms to 2.05 ms in the local 100k trial after using the existing correlation index for option queries.
- Post-CI visual inspection identified an inconsistent synthetic page count and single-bucket chart in the initial screenshot fixture. The test-only commit above separates realistic visual evidence from the pagination test. Inspection of the corrected fixture revealed that MUI's numeric minHeight=1 meant 100%, so empty buckets appeared full height. Explicit CSS pixel lengths fix the semantic visual error; the browser now asserts 25 buckets and a zero-height marker no taller than 2 px compared with a positive count. The same small correction preserves meaningful Tool/Profile column widths on narrow local-scroll tables and keeps the response coverage inline in the summary.

## Targeted tests and visual evidence

First focused run [48774172870](https://github.com/onogai/agent-switchboard/actions/runs/48774172870), commit `8c4b32cc`: **backend and frontend passed**. 24 Python tests (12 read-side, transport, protected API and existing Manager tests; 12 existing activity/correlation Registry tests), 2 frontend model tests, English/locale checks, TypeScript/Vite build and real Manager Chromium Playwright fixture smoke. Coverage includes error/cancelled drilldowns, chronological detail, Back preserving pagination/sort, source/tool Gateway dialogs, invalid queries, unavailable DB, no payload leak, empty/loading/error/retry, keyboard sorting, 1280/390 px and Light/Dark without page-level horizontal overflow.

Second focused run [48774881058](https://github.com/onogai/agent-switchboard/actions/runs/48774881058), commit `847746a4`: **backend and frontend passed** (same 24 Python tests, 2 frontend tests, actual recorder benchmark, build and Chromium smoke).

Initial screenshot artifact [activity-fixture-screenshots (12 PNGs)](https://github.com/onogai/agent-switchboard/actions/runs/48774172870/artifacts/16516514399) was downloaded and visually inspected at both sizes/themes. This initial fixture has artificial pagination and one bucket. The corrected [second-run artifact](https://github.com/onogai/agent-switchboard/actions/runs/48774881058/artifacts/16518047807) was also downloaded and inspected in all 12 combinations. It confirmed the chart zero-height issue described above; the third run supplies the final evidence. Screenshots are from built Manager with synthetic HTTP responses, not production. Each view is captured in both themes and widths. The Activity-specific Playwright script uses the existing Vite preview/fixture approach, Chromium and existing Playwright version. No WebKit/Safari manual validation or production deployment.

Final run [48775492764](https://github.com/onogai/agent-switchboard/actions/runs/48775492764), commit `58504571`: **backend and frontend passed** (24 Python tests, 2 model tests, full Manager build, actual recorder benchmark, Chromium smoke including zero-bucket geometry assertion). Final [12 screenshots](https://github.com/onogai/agent-switchboard/actions/runs/48775492764/artifacts/16518995719) downloaded and visually inspected at 1280 and 390 px, light/dark, all three views. Confirmed correct empty-bucket markers, readable tool-column width with local table scroll, compact inline response summary and coherent counts. Fixture data only.

## N4 — benchmark with actual recorder

Reproduce: `python -m tests.benchmark_activity_reads` on a disposable DB, with existing requirements installed. Seed 100,000 observations over 29 days, 30 sources × 20 tools, three profiles, skewed durations, mixed outcomes/NULL/zero payload measurements and 2,000 reusable tags (60% tagged). Real Activity.provision/record_tool_call and WAL. Five timed read repetitions per query, Python 3.12.16 / SQLite 3.45.1, Ubuntu 24.04 GitHub-hosted x86_64. Independent runs on AWS Linux 7.0.0-1018 and Azure Linux 7.0.0-1020; variability is expected. Exact query parameters and full JSON in artifacts [run 1](https://github.com/onogai/agent-switchboard/actions/runs/48774172870/artifacts/16517194225) [run 2](https://github.com/onogai/agent-switchboard/actions/runs/48774881058/artifacts/16518041032) and [final run 3](https://github.com/onogai/agent-switchboard/actions/runs/48775492764/artifacts/16518571127).

| Query | Run 1 median/max ms | Run 2 median/max ms | Final run 3 median/max ms |
|---|---:|---:|---:|
| Analytics MCP, 30d | 966.15 / 968.98 | 1292.14 / 1340.00 | 1604.42 / 1641.92 |
| Analytics Tool sorted by P95, 30d | 975.94 / 991.08 | 1289.35 / 1290.86 | 1602.78 / 1611.56 |
| Analytics Tool, selective source/profile, 24h | 8.30 / 9.37 | 12.47 / 15.07 | 13.80 / 15.37 |
| Executions sorted by total bytes, 30d | 616.94 / 618.82 | 816.45 / 834.86 | 993.24 / 1000.67 |
| Calls page offset 500, 30d | 503.46 / 505.06 | 675.24 / 685.44 | 834.87 / 848.27 |
| Correlation detail, 30d | 0.73 / 1.10 | 0.91 / 1.26 | 1.21 / 1.54 |

EXPLAIN: broad matching query uses `tool_calls_time (started_at>? AND started_at<?)`; selective query uses `tool_calls_source_time (source_id=? AND started_at>? AND started_at<?)`. Temporary B-trees for window ordering/grouping and aggregate sort are expected. No schema/index change.

| Recorder (100 calls each) | Run 1 baseline/concurrent | Run 2 baseline/concurrent | Final run 3 baseline/concurrent |
|---|---:|---:|---:|
| Saved / attempted | 100/100 both | 100/100 both | 100/100 both |
| Dropped | 0 / 0 | 0 / 0 | 0 / 0 |
| Median ms | 0.66 / 0.46 | 1.44 / 0.61 | 1.42 / 0.62 |
| P95 ms | 0.84 / 0.54 | 36.36 / 1.81 | 2.05 / 1.19 |
| Max ms | 1.42 / 0.82 | 143.23 / 147.07 | 2.86 / 2.85 |

One wide reader completed during each writer experiment (1002.25 ms, 1475.91 ms and 1660.03 ms). No loss observed; this is not proof of zero production contention. Run 2 has sizeable wall-clock latency outliers even without concurrent analytics, so no claimed writer speedup. Broad 30-day aggregation costs roughly 1–1.6 seconds on these runners, not instantaneous; default 24-hour selective queries and correlation detail are much cheaper. No new indexes/cache or speculative scheduler. Retest on operator hardware if scale changes.

## Acceptance and remaining limits

- A1–A4: implementation delivered and targeted SQLite/API/legacy/browser tests passed in three runs. Same read-side semantics across SQL/API/UI. Final regression rerun includes the small visual fixes.
- A5: real Chromium fixture runs and screenshots at 1280/390 and both themes; all three screenshot sets inspected; final chart/column correction passed the browser assertion and visual inspection. New strings use existing English-source localization fallback; no comprehensive new Ukrainian/Spanish translation pass. No WebKit or manual production acceptance.
- A6: actual 100k benchmark, EXPLAIN, saved/dropped counts and writer latency measured in three independent runner jobs. Focused branch-only CI workflow added because existing push triggers do not cover this feature branch and connector has no dispatch action. It uses existing test infrastructure without full deployment regression. Review whether to keep branch-specific trigger or integrate the check into standard CI before merge.
- Local isolated development tests used a fixture DB and copied HTTP helper; actual dependency/Manager validation is the GitHub-hosted run, not the local transpilation check. No complete tracing, no immutable cross-request snapshot, no inferred Jobs, no production data.
- Independent code review, full infrastructure regression, merge and deployment not performed. No production changes.

## Post-code-review cleanup (P3.1–P3.4)

Independent [code review](activity-analytics-code-review.md), commit `28953e64`, approved the product with four non-blocking findings. All four were addressed in `1d6a245b`; browser-only synchronization and accessible-locator refinements in `1c4e63bc` and `e228bbf7`.

- P3.1: shared Pagination distinguishes an empty stale page with a nonzero total from no matching observations, shows the real total, and offers First page/Previous without changing rolling windows or backend paging. Calls and Executions show no-match copy only for total=0.
- P3.2: Appearance browser fixture serves the new Analytics DTO and waits for a successful, named MCP row before screenshots.
- P3.3: Activity browser fixture filters the actual four observations by period/source/tool/profile/status/tag; two tagged calls have distinct profiles. Tests assert actual returned/rendered rows, cancellation, chronological scoped correlation and clear-filter action, reset, nondefault period/profile in the Gateway tool dialog and Open Analytics. Stale-page recovery is exercised after the paging drilldown. Both themes and widths remain covered.
- P3.4: standard Manager frontend CI runs Activity smoke after the existing Chromium install and uploads its screenshots. Backend/model tests remain discovered by the existing standard CI. Activity benchmark is manual-only with bash pipefail, no duplicate permanent matrix. The temporary feature-branch push trigger used for validation was removed in `4923b161`; main/PR triggers are unchanged.
- Small semantic cleanup: rename sourceName to registryLabel (source/tool/profile label fallback); remove unused drilldownScope. No changes to backend, SQL, database, recorder, Tasks, Telegram, authorization or contracts.

Validation: standard Manager frontend CI [first run](https://github.com/onogai/agent-switchboard/actions/runs/48785922034) and [second run](https://github.com/onogai/agent-switchboard/actions/runs/48786489757) passed model/build and Host smoke, but the new Activity period selection timed out. The second run's diagnostic identifies the exact-name combobox locator (not an API request); `e228bbf7` uses the nonexact accessible label already used by the original smoke, keeping the narrow period interaction. [Third run](https://github.com/onogai/agent-switchboard/actions/runs/48786983047) **passed all standard frontend checks**, including Activity (with the narrow period interaction), Host, Manager build/model, Tasks frontend checks and Appearance (Chromium and WebKit). [Activity screenshots](https://github.com/onogai/agent-switchboard/actions/runs/48786983047/artifacts/16523809982) and [Appearance screenshots](https://github.com/onogai/agent-switchboard/actions/runs/48786983047/artifacts/16523327796) uploaded successfully. Subsequent commits change only the temporary CI trigger and documentation. No backend changes or need to repeat the previously measured benchmark. No full infrastructure regression, merge or deployment.
