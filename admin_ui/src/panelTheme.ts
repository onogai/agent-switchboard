import type { Mode } from './appearance'

/** Only the current registered panel's same-origin document is a presentation target. */
export function applyPanelTheme(frame: HTMLIFrameElement | null, expectedPath: string, mode: Mode) {
  if (!frame) return
  frame.style.colorScheme = mode
  try {
    const doc = frame.contentDocument
    if (!doc?.documentElement || doc.URL === 'about:blank') return
    const url = new URL(doc.URL)
    if (url.origin !== window.location.origin || !url.pathname.startsWith(expectedPath)) return
    doc.documentElement.setAttribute('data-sb-theme', mode)
  } catch { /* initial, missing or inaccessible document */ }
}
