import { createContext, useContext, useLayoutEffect, useMemo, useState, type ReactNode } from 'react'
import { CssBaseline, ThemeProvider, createTheme } from '@mui/material'

export type Mode = 'light' | 'dark'
export type Preference = Mode | 'system'
export const THEME_KEY = 'switchboard.admin.theme'
export const MEDIA = '(prefers-color-scheme: dark)'
export const tokens = {
  light: { page: '#f5f7fb', surface: '#ffffff', raised: '#ffffff', text: '#17243a', muted: '#5f6e84', border: '#e4e9f1', 'control-border': '#7c8b9e', accent: '#2456a7', 'on-accent': '#ffffff', hover: '#edf2fa', success: '#22734a', warning: '#8a5700', error: '#b23737' },
  dark: { page: '#101722', surface: '#182231', raised: '#202d3f', text: '#edf2f8', muted: '#aebbd0', border: '#354459', 'control-border': '#8494aa', accent: '#8cb8ff', 'on-accent': '#10213a', hover: '#26354a', success: '#83d6aa', warning: '#f1c47a', error: '#f0a0a0' },
}
export function readPreference(): Preference {
  try {
    const value = window.localStorage.getItem(THEME_KEY)
    return value === 'dark' || value === 'system' ? value : 'light'
  } catch { return 'light' }
}
function resolve(preference: Preference): Mode {
  return preference === 'system' ? (window.matchMedia(MEDIA).matches ? 'dark' : 'light') : preference
}
function applyRoot(mode: Mode) {
  const root = document.documentElement
  root.style.colorScheme = mode
  root.style.backgroundColor = tokens[mode].page
  for (const [name, value] of Object.entries(tokens[mode])) root.style.setProperty('--sb-' + name, value)
}
export function initializeAppearance() { applyRoot(resolve(readPreference())) }
export function makeTheme(mode: Mode) {
  const t = tokens[mode]
  return createTheme({
    palette: {
      mode,
      primary: { main: t.accent, contrastText: t['on-accent'] },
      background: { default: t.page, paper: t.surface },
      text: { primary: t.text, secondary: t.muted },
      divider: t.border,
      action: { hover: t.hover, selected: t.hover },
      success: { main: t.success, dark: t.success, contrastText: t.page },
      warning: { main: t.warning, dark: t.warning, contrastText: t.page },
      error: { main: t.error, dark: t.error, contrastText: t.page },
    },
    shape: { borderRadius: 12 },
    typography: {
      fontFamily: 'Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif',
      fontSize: 14, body1: { fontSize: 14 }, body2: { fontSize: 13 },
      h5: { fontSize: 24, fontWeight: 700 }, h6: { fontSize: 18, fontWeight: 650 },
    },
    components: {
      MuiPaper: { styleOverrides: { root: { backgroundImage: 'none' } } },
      MuiButton: { defaultProps: { disableElevation: true }, styleOverrides: { root: { borderRadius: 8, textTransform: 'none', fontWeight: 650, '&.Mui-focusVisible': { outline: '2px solid ' + t.accent, outlineOffset: 2 } } } },
      MuiOutlinedInput: { styleOverrides: { root: { borderRadius: 8, '& .MuiOutlinedInput-notchedOutline': { borderColor: t['control-border'] } } } },
      MuiCard: { styleOverrides: { root: { border: '1px solid ' + t.border, boxShadow: 'none' } } },
    },
  })
}
const AppearanceContext = createContext<{ preference: Preference; mode: Mode; setPreference: (value: Preference) => void }>({ preference: 'light', mode: 'light', setPreference: () => {} })
export const useAppearance = () => useContext(AppearanceContext)
export function AppearanceProvider({ children }: { children: ReactNode }) {
  const [preference, setPreferenceState] = useState(readPreference)
  const [systemMode, setSystemMode] = useState<Mode>(() => resolve('system'))
  const mode = preference === 'system' ? systemMode : preference
  useLayoutEffect(() => {
    if (preference !== 'system') return
    const media = window.matchMedia(MEDIA)
    const update = () => setSystemMode(media.matches ? 'dark' : 'light')
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [preference])
  useLayoutEffect(() => applyRoot(mode), [mode])
  const theme = useMemo(() => makeTheme(mode), [mode])
  function setPreference(value: Preference) {
    if (value === 'system') setSystemMode(resolve(value))
    setPreferenceState(value)
    try { window.localStorage.setItem(THEME_KEY, value) } catch { /* browser storage unavailable */ }
  }
  return <AppearanceContext.Provider value={{ preference, mode, setPreference }}>
    <ThemeProvider theme={theme}><CssBaseline />{children}</ThemeProvider>
  </AppearanceContext.Provider>
}
