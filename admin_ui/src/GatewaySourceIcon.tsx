import { Box, Tooltip } from '@mui/material'
import { CableRounded, ExtensionRounded, HelpOutlineRounded } from '@mui/icons-material'
import type { GatewaySource } from './adminApi'

// Reuse the same Switchboard mark as the Manager header and browser favicon.
const switchboardMarkUrl = new URL('./switchboard-mark.svg', import.meta.url).href

export function SourceIcon({ source }: { source?: GatewaySource }) {
  if (!source) return <Box aria-hidden="true" sx={{ width: 24, height: 24, flexShrink: 0, display: 'grid', placeItems: 'center', color: 'text.secondary' }}><HelpOutlineRounded fontSize="small" /></Box>
  if (source.id === 'switchboard') {
    return <Box component="img" src={switchboardMarkUrl} alt="" aria-hidden="true"
      sx={{ width: 24, height: 24, flexShrink: 0, borderRadius: 1 }} />
  }
  if (!source.addon) return <Box sx={{ width: 24, height: 24, flexShrink: 0, display: 'grid', placeItems: 'center', color: 'text.secondary' }}><CableRounded fontSize="small" /></Box>
  return <Tooltip title={`Managed add-on: ${source.addon.name}`}>
    <Box sx={{ display: 'flex', alignItems: 'center', flexShrink: 0, color: 'text.secondary' }}>
      {source.addon.icon
        ? <Box component="img" src={source.addon.icon} alt="" aria-hidden="true"
            sx={{ width: 24, height: 24, display: 'block', borderRadius: 1 }} />
        : <ExtensionRounded sx={{ fontSize: 22 }} />}
    </Box>
  </Tooltip>
}

