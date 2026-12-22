import { useLayoutEffect, useRef, useState } from 'react'
import { Link as RouterLink, Navigate, Route, Routes, useLocation, useParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, AppBar, Box, Button, Card, CardContent, CircularProgress,
  Container, Tab, Tabs, TextField, Toolbar, Typography,
} from '@mui/material'
import { adminApi, clearAdminCsrf, type AddonPanel } from './adminApi'
import { GatewayPage } from './GatewayPage'
import { HostPage } from './HostPage'
import { SecurityPage } from './SecurityPage'
import { ActivityPage } from './GatewayActivity'
import { LanguageSwitcher } from './LanguageSwitcher'
import { AppearanceSwitcher } from './AppearanceSwitcher'
import { useAppearance } from './appearance'
import { applyPanelTheme } from './panelTheme'

// Vite resolves this source SVG to a /admin/assets/... URL in production.
// The same vector source is also used as the browser favicon.
const switchboardMarkUrl = new URL('./switchboard-mark.svg', import.meta.url).href

function SwitchboardBrand({ admin = false }: { admin?: boolean }) {
  const size = admin ? 32 : 26
  return <Box sx={{ display: 'flex', alignItems: 'center', gap: { xs: 0.75, sm: 1 }, flexShrink: 0, minWidth: 0, gridColumn: 1, gridRow: 1 }}>
    <Box component="img" src={switchboardMarkUrl} alt="" aria-hidden="true"
      sx={{ width: { xs: admin ? 28 : 24, sm: size }, height: { xs: admin ? 28 : 24, sm: size }, flexShrink: 0, display: 'block' }} />
    <Typography variant={admin ? 'h5' : 'subtitle1'} fontWeight={admin ? 700 : 800} noWrap
      sx={{ letterSpacing: admin ? 'normal' : '-.02em', fontSize: { xs: admin ? 19 : 14, sm: admin ? undefined : 16 } }}>
      {admin ? 'Switchboard Admin' : 'Switchboard'}
    </Typography>
  </Box>
}

function Login() {
  const client = useQueryClient()
  const [pin, setPin] = useState('')
  const submit = useMutation({
    mutationFn: () => adminApi.login(pin),
    onSuccess: () => { clearAdminCsrf(); setPin(''); client.invalidateQueries({ queryKey: ['admin-session'] }) },
  })
  return <Container maxWidth="xs" sx={{ pt: { xs: 4, sm: 12 } }}>
    <Card><CardContent sx={{ p: { xs: 2, sm: 4 } }}>
      <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 1, mb: 2 }}>
        <SwitchboardBrand admin />
        <Box sx={{ display: 'flex', alignItems: 'center' }}><LanguageSwitcher compact /><AppearanceSwitcher /></Box>
      </Box>
      <Typography color="text.secondary" sx={{ mb: 3 }}>Enter your six-digit PIN.</Typography>
      <Box component="form" onSubmit={event => { event.preventDefault(); submit.mutate() }}>
        <TextField label="PIN" type="password" value={pin}
          onChange={event => setPin(event.target.value)}
          inputProps={{ maxLength: 6, inputMode: 'numeric', pattern: '[0-9]{6}' }}
          fullWidth required autoFocus />
        <Button variant="contained" type="submit" fullWidth sx={{ mt: 2 }}
          disabled={submit.isPending || !/^[0-9]{6}$/.test(pin)}>Sign in</Button>
      </Box>
      {submit.error && <Alert severity="error" sx={{ mt: 2 }}>{submit.error.message}</Alert>}
    </CardContent></Card>
  </Container>
}

function ManagedAddonFrame({ panels }: { panels: AddonPanel[] }) {
  const { instance } = useParams()
  const panel = panels.find(value => value.instance === instance)
  const { mode } = useAppearance()
  const frame = useRef<HTMLIFrameElement>(null)
  const path = panel ? '/admin/addon-ui/' + encodeURIComponent(panel.instance) + '/' : ''
  useLayoutEffect(() => { if (path) applyPanelTheme(frame.current, path, mode) }, [path, mode])
  if (!panel) return <Alert severity="warning">Add-on UI not installed.</Alert>
  return <Box component="iframe" title={panel.title} ref={frame} src={path}
      onLoad={() => applyPanelTheme(frame.current, path, mode)}
      sx={{ display: 'block', border: 0, width: '100%', flex: 1, minHeight: 0, colorScheme: mode }} />
}

function Manager({ pinRequired }: { pinRequired: boolean }) {
  const location = useLocation()
  const client = useQueryClient()
  const panelsQuery = useQuery({ queryKey: ['addon-ui'], queryFn: adminApi.addonPanels,
    refetchInterval: 30_000, retry: false })
  const panels = panelsQuery.data?.panels || []
  const current = location.pathname.startsWith('/addons/') ? '/addons/' + location.pathname.split('/')[2]
    : location.pathname.startsWith('/activity') ? '/activity'
    : location.pathname.startsWith('/security') ? '/security'
    : location.pathname.startsWith('/host') ? '/host'
    : '/gateway'
  const embedded = current.startsWith('/addons/')
  const logout = async () => {
    await adminApi.logout()
    clearAdminCsrf()
    client.clear()
    window.location.assign('/admin/')
  }
  return <Box sx={embedded ? { height: '100vh', '@supports (height: 100dvh)': { height: '100dvh' }, display: 'flex', flexDirection: 'column' } : { minHeight: '100vh' }}>
    <AppBar position="sticky" color="inherit" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider', flexShrink: 0 }}>
      <Toolbar variant="dense" sx={{
        display: { xs: 'grid', md: 'flex' },
        gridTemplateColumns: 'minmax(0, 1fr) auto auto', gridTemplateRows: '44px 44px',
        columnGap: { xs: 0.75, sm: 2 }, rowGap: 0,
        minHeight: { xs: '88px !important', md: '48px !important' }, px: { xs: 1.5, sm: 3 },
      }}>
        <SwitchboardBrand />
        <Tabs value={current} variant="scrollable" scrollButtons="auto" allowScrollButtonsMobile
          aria-label="Main navigation" sx={{ minHeight: { xs: 44, md: 44 }, flex: 1, minWidth: 0, gridColumn: '1 / -1', gridRow: 2,
            '& .MuiTab-root': { minHeight: { xs: 44, md: 48 }, minWidth: 0, px: { xs: 1, sm: 1.75 }, py: 0, fontSize: 13 },
          }}>
          <Tab label="Gateway" value="/gateway" component={RouterLink} to="/gateway" />
          <Tab label="Activity" value="/activity" component={RouterLink} to="/activity" />
          <Tab label="MCP Host" value="/host" component={RouterLink} to="/host" />
          {panels.map(panel => <Tab key={panel.instance} label={panel.title}
            value={'/addons/' + panel.instance} component={RouterLink} to={'/addons/' + panel.instance} />)}
          <Tab label="Security" value="/security" component={RouterLink} to="/security" />
        </Tabs>
        <Box sx={{ gridColumn: 2, gridRow: 1, display: 'flex', alignItems: 'center', flexShrink: 0 }}><LanguageSwitcher compact /><AppearanceSwitcher /></Box>
        {pinRequired && <Button size="small" color="inherit" onClick={logout} sx={{ flexShrink: 0, gridColumn: 3, gridRow: 1, whiteSpace: 'nowrap', px: { xs: 0.5, sm: 1 } }}>Log out</Button>}
      </Toolbar>
    </AppBar>
    <Container maxWidth={false} sx={{
      px: embedded ? '0 !important' : { xs: 1.5, md: 3 },
      py: embedded ? 0 : { xs: 2, md: ['/gateway', '/activity', '/host', '/security'].includes(current) ? 1.25 : 2.5 },
      ...(embedded ? { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 } : {}),
    }}>
      <Routes>
        <Route path="/" element={<Navigate to="/gateway" replace />} />
        <Route path="/overview" element={<Navigate to="/gateway" replace />} />
        <Route path="/security" element={<SecurityPage pinRequired={pinRequired} />} />
        <Route path="/gateway" element={<GatewayPage />} />
        <Route path="/activity" element={<ActivityPage />} />
        <Route path="/host" element={<HostPage pinRequired={pinRequired} />} />
        <Route path="/addons/:instance/*" element={<ManagedAddonFrame panels={panels} />} />
        <Route path="*" element={<Typography>Page not found.</Typography>} />
      </Routes>
    </Container>
  </Box>
}

export default function App() {
  const result = useQuery({ queryKey: ['admin-session'], queryFn: adminApi.session, refetchInterval: 30_000 })
  if (result.isLoading) return <Box sx={{ display: 'flex', justifyContent: 'center', p: 8 }}><CircularProgress /></Box>
  if (result.error) return <Alert severity="error">{result.error.message}</Alert>
  return result.data && (!result.data.pin_required || result.data.authenticated)
    ? <Manager pinRequired={result.data.pin_required} /> : <Login />
}
