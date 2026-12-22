# Switchboard UI Consistency & UX Audit

2026-12-11 — findings and proposed scope, not an implementation approval.

## Evidence and limits

Source review pinned to Manager/Core `3f89a24711f5f8fb19e4f677070570707dfca5bb`, Tasks `3bf7bcb5a42ce91d3d80b4c5725764e5b0e300b9`, Telegram `c3f1be322d8d6a78766c0c3df86e25a16c30801a`. Includes the operator's screenshot showing a light Manager shell and dark Tasks panel. No fresh interactive browser session, mobile screenshots, contrast measurements, or live mutation tests were performed; those remain acceptance work. Visual risks below are not represented as reproduced defects. Runtime code unchanged.

## Findings

| ID | Priority | Finding / evidence | Proposed correction |
|---|---|---|---|
| F1 | High | Confirmed theme mismatch. Core `admin_ui/src/main.tsx` hardcodes MUI light mode and light palette/card colors. `App.tsx:ManagedAddonFrame` does not set a theme contract. Tasks `ui/style.css` uses light/dark Canvas/CanvasText; Telegram `telegram_service/admin_ui.html` independently uses prefers-color-scheme and its own palette. | One global Light / Dark / System preference owned by Manager. |
| F2 | High | Three palettes, three accents, different radius/spacing and font stacks. Tasks 8px cards vs Manager/Telegram 12px; Manager Inter/system, add-ons system. Core card border/shadow are light-specific. | Small shared semantic design-token contract, including dark palette and status colors. Theme-aware MUI overrides, matching native CSS. |
| F3 | Medium | Layout differs: Gateway 1440px, Tasks 1450px with 20/24px padding, Telegram 1320px with 24/24/56px padding; Activity/Security/Host use other container patterns. Manager adds desktop container padding around a viewport-height iframe. Screenshot shows a visually separate inset panel. | Consistent page canvas, width/gutters, heading hierarchy and embedded scroll ownership. Preserve intentional wide tables and narrow forms. Verify no horizontal page overflow or double vertical scrolling. |
| F4 | Medium | Actions/dialogs differ: Tasks uses native confirm for Run/Delete, Telegram native dialogs plus inline forms, Manager MUI dialogs and contextual menus. Tasks Job detail puts result JSON and artifacts in the same modal as usage. | Shared rules for primary/contextual/destructive actions; explicit confirmations with impact and feedback; advanced diagnostics on demand. No changes to authorization or operation semantics. |
| F5 | Medium | Information density varies. Tasks Usage already has three tabs and collapsed coverage; Tasks Jobs has separate current and retained counters. Telegram displays four summary counts on all tabs. Activity displays call/error summary plus paginated detailed table. | Preserve useful current queue and activity health indicators. Move secondary inventory/technical counters to the relevant tab or disclosure when they do not inform an action; do not delete data. No repeated redesign of the new Usage tabs. |
| F6 | Medium | Locale and formatting are inconsistent. Manager uses switchboard.admin.locale with English/Ukrainian/es-ES catalogs and some languageTag formatting; Telegram reads that key and localizes marked text; Tasks mostly English and browser-default Intl/date formatting. Manager language switch reloads the document. | Reuse current language preference; align user-facing labels and date/number locale gradually. Do not translate IDs, logs, schemas or technical data. |
| F7 | Medium | Responsive mechanisms already exist but differ. Manager mobile toolbar has brand, language and logout in fixed first-row columns; Activity has a wide scrollable table; Tasks tables are nowrap with scroll wrappers; Telegram switches grid layouts. | Test 390px and desktop; compact appearance selector, no clipped controls, table-local horizontal scroll only. Keyboard focus, selected tabs, disabled/busy states and contrast verification. |

### Page-specific disposition

- Gateway: keep existing compact source matrix, profile columns, quick filters and contextual management; use semantic colors and consistent spacing. Preserve permission review and bulk operation previews.
- Activity: keep filters, error/call counts, durations, sizes and pagination; improve only consistency and scanability. Do not remove operationally useful counts.
- MCP Host: current pinned Core already contains the separate completed UX implementation (Installed / Recipes / Activity, contextual actions, compact review with advanced details). Preserve this work. Follow its implementation report, not the older MVP screens. Do not reopen deployment/recipe architecture.
- Tasks: keep Tasks/Jobs/Usage structure and the recently compacted Quotas/Tokens/By Task views. Align styling and dialogs; reduce repetitive bookkeeping only where clearly low-value. Preserve quota provenance and distinction between zero and unknown.
- Telegram: prioritize configured aliases/bots, connection health and sends; move low-value global inventory counters to the corresponding view or remove from the default presentation. Retain all operator functions and test-send safeguards.
- Security: retain explicit PIN/OAuth/access-policy separation and warnings; align section headers, form widths and button placement; no security policy changes.

## Proposed R1 — global appearance (first deliverable)

- Global selector near language in the Manager header (compact accessible control; include login if practical). Values Light, Dark, System; default Light to preserve the established Manager appearance unless the operator chooses otherwise. Store only a browser-local preference, e.g. `switchboard.admin.theme`; invalid/unavailable storage gracefully falls back to default. This is global within the UI/browser, not a server-wide account setting or cross-device sync.
- Resolve System using the OS media query and listen for changes only when appropriate. Build the actual MUI theme from the resolved mode; update the document root and iframe CSS color-scheme. Live switch without reload, losing current filters, or re-running requests.
- CSS Color Adjustment specifies preferred color-scheme propagation into embedded documents (https://drafts.csswg.org/css-color-adjust/ ; https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-color-scheme). Chrome's modern guidance documents Safari iframe limitations (https://developer.chrome.com/docs/modern-web-guidance/guides/visual-design/dark-mode). Do not rely solely on browser inheritance for supported first-party panels.
- Existing managed panels are trusted same-origin documents served through Manager's existing proxy. Minimal explicit handoff: Manager sets a documented root attribute (proposed `data-sb-theme="light|dark"`) on frame load and resolved-mode changes; only modify that attribute, no broad CSS/DOM injection. Guard unavailable/inaccessible documents; old add-ons can ignore the attribute. Native CSS explicitly honors the attribute in both panels, with system fallback when absent. Alternative lightweight message protocol only if a concrete need arises; no event bus, backend theme API, or change to the trusted iframe/CSRF model. Verify direct standalone access remains usable.
- No iframe remount or reload on appearance change. Preserve forms, dialogs, filters, selected tabs and scroll where practical. Apply explicit scheme consistently to native controls and backgrounds; verify startup/reload flicker. No credentials in the theme contract.

## Proposed R2 — minimal UI contract

- Define a small semantic palette: page/surface/raised surface, primary and muted text, border, accent, hover/selected, success/warning/error, focus; both light/dark. Font family, base size, heading scale, 4/8px spacing convention, common card/control radius and content width/gutter. Map to MUI theme and CSS custom properties with the same values; avoid default light-only shadows and unsafe contrast.
- Document token names and reference CSS; use existing shared package/submodule mechanism only if it demonstrably reduces duplication without deployment complexity. No new UI framework, remote CSS/CDN, runtime package, mandatory Manager dependency or build pipeline for plain HTML panels. Prefer a tiny portable stylesheet and existing local build/copy mechanism.
- Shared interaction rules: concise title and one primary action, contextual secondary actions, visible pending/error/empty states, explicit destructive confirmation, meaningful status not color alone, advanced/raw data behind disclosure. Compact information density with mobile tap targets.

## Proposed R3 — scoped UX polish

Apply F3–F7 in small independently reviewable changes after R1/R2. Preserve recently completed Gateway and Host flows. Do not turn this into a comprehensive UI rewrite or change business semantics. Prioritize visible improvements and operator workflows; leave optional polish separate.

## Acceptance and test approach

1. Light/Dark/System switch updates shell, Tasks and Telegram immediately; persists reload; System follows OS changes and explicit modes override them. No lost form/filter state or extra data fetch caused by switching. Standalone fallback, blocked storage, legacy panel compatibility.
2. Actual browser smoke using existing Manager frontend CI/Playwright fixture infrastructure (Ubuntu 24.04 runner). Desktop and 390px in both themes; iframe first load, navigation, live switch, reload, keyboard focus, dialogs and table overflow. Check Chromium and at least one Safari/WebKit verification for theme propagation; distinguish automation from actual Safari manual check.
3. Before/after screenshots from representative real or fixture-backed pages (label fixture data); operator acceptance on deployed desktop/mobile after normal review. Verify contrast of text/status/focus and native controls; no claim of accessibility conformance without testing.
4. Existing targeted frontend/unit/build and add-on UI tests. Preserve Gateway access controls, Host immutable approval, Manager PIN/CSRF and Tasks/Telegram runtime. No full infrastructure regression for CSS-only changes unless justified by a real contract change.

## Scope decision

Recommend one cross-repository R1/R2 brief first (Core, Tasks, Telegram), then targeted R3 UX fixes. No backend/storage/service/deployment changes for appearance. The only persisted setting is local UI preference. Existing MCP Host UX work is explicitly excluded from redesign. The audit is source-based; visual audit remains open.
