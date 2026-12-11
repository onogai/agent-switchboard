# Switchboard — Global Appearance & UI Design Contract

Implementation Brief, revision 1 — 2026-12-11

## Goal and scope

Deliver one visually coherent Switchboard Manager, including its trusted managed Tasks and Telegram iframes. Implement R1 (Global Appearance) and R2 (UI Design Contract) from [the audit](ui-consistency-audit.md); include the minimal layout fixes required for consistency. The product owner approved this direction. Broader R3 workflow polish remains a separate iteration.

Repositories:
- `onogai/agent-switchboard`: Manager shell, MUI theme, existing frontend and browser tests.
- `onogai/agent-switchboard-tasks`: existing native Tasks UI and tests.
- `onogai/agent-switchboard-telegram`: existing native Telegram UI and tests.

Base implementation on current main in each repository, preserving the completed compact Usage Dashboard and MCP Host UX. Audit references: Core 3f89a247, Tasks 3bf7bcb, Telegram c3f1be3. Review any subsequent changes before editing.

## R1 — One global appearance preference

1. Manager owns one preference: Light, Dark or System. The default is Light (preserve current Manager behavior); System is opt-in. Store the preference, not the resolved mode, under `switchboard.admin.theme` in browser localStorage. No backend/account setting; no cross-device synchronization. Invalid or unavailable storage must not block UI.
2. Provide one compact, clearly labeled, accessible appearance selector in the Manager header alongside language; accessible on desktop and at 390px. Use existing MUI controls/icons. Support keyboard navigation and meaningful translated labels in English, Ukrainian and Spanish. The login screen respects the same preference; expose its selector if it fits without clutter.
3. Resolve System from matchMedia('(prefers-color-scheme: dark)'); react to media changes in System only. Build MUI palette from the resolved light/dark mode. Set document root color-scheme accordingly, including native inputs/scrollbars. Remove fixed light-only surface, border and shadow overrides. Set initial theme before visible UI where practical, without blocking startup.
4. Theme change is presentation-only: no location reload, query client replacement, iframe remount, auth/session changes, network request or state reset. Retain active route, local filters, unsaved input, open details and scroll position where practical. Do not change language-switch semantics in this iteration.
5. For a registered trusted same-origin managed iframe, set `data-sb-theme="light|dark"` on its documentElement on iframe load and resolved-mode change; set the iframe element's CSS color-scheme as well. Use the existing React lifecycle/ref/onLoad; validate the frame's document is same-origin and safely handle absent/inaccessible documents. Do not write to arbitrary frames or inject scripts/styles; no postMessage bus, polling, or new API. Restrict changes to presentation.
6. Both first-party add-ons recognize the explicit attribute. A valid explicit value wins over prefers-color-scheme; absent/invalid value falls back to system preference. Set matching root color-scheme for native controls. Standalone access remains functional without Manager or a backend preference. Old panels may ignore the new attribute; do not make theme support mandatory for panel registration.

## R2 — Minimal design contract

The reference contract below is the canonical presentation baseline. Preserve Core's existing light palette as much as possible. Use MUI's existing theme facilities in Manager, and small CSS custom-property mappings in the existing add-on assets (Tasks stylesheet, Telegram inline stylesheet). A shared runtime package/submodule, remote CSS and generation pipeline are not required. Keep the token mappings small and explicit; verify parity in tests. No new framework or production dependency.

### Semantic colors

| Token (CSS: --sb-*) | Light | Dark | Purpose |
|---|---|---|---|
| page | #f5f7fb | #101722 | Page canvas |
| surface | #ffffff | #182231 | Cards, forms, dialogs |
| raised | #ffffff | #202d3f | Elevated/selected surface |
| text | #17243a | #edf2f8 | Main text |
| muted | #607086 | #aebbd0 | Secondary text |
| border | #e4e9f1 | #354459 | Decorative dividers |
| control-border | #8190a3 | #8494aa | Input/control boundaries where needed for contrast |
| accent | #2456a7 | #8cb8ff | Primary action, links, selected tab, focus |
| on-accent | #ffffff | #10213a | Text on accent fill |
| hover | #edf2fa | #26354a | Hover/selected tint |
| success | #22734a | #83d6aa | Success text/icon |
| warning | #8a5700 | #f1c47a | Warning text/icon |
| error | #b23737 | #f0a0a0 | Error text/icon |

Use semantic aliases rather than arbitrary new colors; gradients and optional shadows are not essential. In MUI map palette.mode, primary/contrastText, background, text, divider and status colors; ensure generated variants (including warning.dark and disabled states) remain legible on both surfaces. Audit existing hardcoded colors and native Canvas/CanvasText usage, including Tasks charts/progress and Telegram's primary-button text. Normal text contrast target >=4.5:1; large text and meaningful controls/focus >=3:1. Decorative dividers need not meet control-boundary contrast. Adjust provisional tokens if measured contrast requires it, updating all three mappings and this table together. Do not signal state with color alone.

### Typography, spacing and geometry

- Common family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif. Use locally available fonts; no font download or new font asset. Base body 14px; small secondary text 12–13px; page title approximately 24px/700–750; section heading 18px/600–700. Preserve hierarchy, not pixel-perfect parity between frameworks.
- 4/8px spacing scale. Typical page gutter 24px desktop, 12px narrow; section gap 16px; controls gap 8px; card padding 12–16px. Shared content max-width around 1440px (including gutters; make intentional wider tables/narrow forms exceptions). Avoid double padding by Manager plus embedded panel.
- Cards/dialog radius 12px; controls 8px. Dense desktop table rows/controls, approximately 32–36px; adequate narrow-screen targets (prefer 44px for touch controls). Keep focus visible and modal controls reachable. No large decorative whitespace or giant headings.
- Manager retains the existing compact navigation and panel structure. Align shell and iframe canvas, page title, tabs and controls. Prefer one vertical scroll owner for embedded routes (existing iframe scrolling is acceptable); remove unnecessary outer iframe-route padding/overflow and account for actual header height. Do not hide overflowing content or alter regular page scrolling. Long tables may scroll horizontally inside their own wrappers, not the whole page.
- Existing states: loading, empty, unavailable/error, pending, disabled, selected; use readable status text and semantic colors. One primary action for an ordinary flow, contextual secondary actions, explicit destructive confirmation, technical details behind disclosure where already appropriate. Preserve all behavior. These are conventions for this and future UI work, not an instruction to rewrite every existing component.

## R3 — Explicit exclusions

Do not redesign Gateway access matrix, Activity workflows, MCP Host install/approval flows, Tasks/Jobs/Usage structure or Telegram forms. Do not remove operational counters, change analytics, add translations to every old screen, change business semantics, authorization, proxy/CSRF, API, database, Docker, deployment contracts or standalone operation. Additional interaction and information-density findings (audit F4–F6) remain candidates for later UX Polish. Fix only concrete theme/layout problems required by R1/R2.

## Acceptance

A1. Manager, Tasks and Telegram show the same resolved theme in explicit Light and Dark regardless of OS preference. System follows the OS, including changes while open. Theme is retained on reload; default Light, invalid storage and unavailable storage are covered.
A2. Switch theme with Tasks Usage period/account/view and a Telegram draft form present. Active iframe/document identity, navigation, values and dialog state survive. Verify no reload or theme-caused data fetch (independent existing polling/refetches are allowed). Navigate to other managed panels after switching; initial load receives the correct theme.
A3. Direct add-on UI without a parent remains functional and follows System; a legacy panel without theme support still renders; missing/unavailable iframe is handled gracefully. Old/new version skew must not block operation. No security or authentication changes.
A4. Color/typography/geometry tokens match across three repos. Actual computed backgrounds, text, controls, selected tabs, charts, focus and status colors are readable in both modes. Verify representative text/control contrast, record measurements; do not claim full WCAG conformance.
A5. Render Gateway, Activity, MCP Host, Security, Tasks and Telegram at desktop (~1280px or wider) and 390px. Global appearance selector accessible, no whole-page horizontal overflow or nested vertical scroll trap, no clipped controls, local table scrolling. Capture representative light/dark screenshots of shell and both add-ons at both widths; label synthetic fixtures. Before/after screenshots where practical, not fabricated.
A6. Existing frontend/unit/build and relevant add-on UI tests pass. Reuse Core's current Playwright CI on Ubuntu 24.04 and fixture server. Browser checks should load actual pinned Tasks and Telegram HTML/CSS/JS with deterministic HTTP fixtures, not a mock panel that merely copies the theme selector. Check Chromium and WebKit or actual Safari; identify which was tested and report unavailable engine/manual checks separately. Test real iframe load, computed styles, live preference, persistence, system override and state retention. Avoid new test framework or full infrastructure regression for this frontend-only change.

## Implementation and review order

1. Prepare concise cross-repo plan and verify the actual current revisions. Implement theme resolution, selector, palette and iframe handoff in Manager; preserve query/router identity.
2. Implement attribute precedence and matching design tokens in Tasks and Telegram. Apply only necessary embedded layout/responsive fixes. Update documentation with the small UI contract.
3. Extend existing unit/frontend checks and use existing Manager browser smoke infrastructure to verify the real add-on assets at exact feature revisions. Keep test dependency/pin changes test-only; no secrets or external live service needed.
4. Self-review correctness, simplicity, version-skew compatibility, visual consistency and regressions. Record exact commits, tests, screenshots and limitations in a short implementation report in Core. Independent review before coordinated merge; no production deployment until approved.
5. Coordinated rollout: new add-ons can be installed before Manager (system fallback); new Manager can run with old add-ons (best-effort old appearance). After all three are updated, all first-party panels must honor explicit mode. No state migration or reinstall.

## Decision record

Default Light, browser-local preference, explicit same-origin root attribute rather than a message protocol, common small token mapping rather than a new shared runtime dependency, and R3 exclusions are proposed concrete defaults under the approved direction. Report any departure. This document does not establish that the visual audit or implementation has passed.
