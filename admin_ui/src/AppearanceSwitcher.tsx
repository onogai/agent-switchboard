import { IconButton, Menu, MenuItem } from '@mui/material'
import LightModeOutlined from '@mui/icons-material/LightModeOutlined'
import DarkModeOutlined from '@mui/icons-material/DarkModeOutlined'
import SettingsBrightnessOutlined from '@mui/icons-material/SettingsBrightnessOutlined'
import { useState } from 'react'
import { useAppearance, type Preference } from './appearance'
import { tx } from './i18n'

const choices = [{ value: 'light', label: 'Light' }, { value: 'dark', label: 'Dark' }, { value: 'system', label: 'System' }] as const
export function AppearanceSwitcher() {
  const { preference, setPreference } = useAppearance()
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  const Icon = preference === 'light' ? LightModeOutlined : preference === 'dark' ? DarkModeOutlined : SettingsBrightnessOutlined
  const label = tx('Appearance') + ': ' + tx(choices.find(item => item.value === preference)!.label)
  return <>
    <IconButton size="small" aria-label={label} title={label} aria-haspopup="menu" aria-expanded={Boolean(anchor)}
      onClick={event => setAnchor(event.currentTarget)} sx={{ width: { xs: 44, md: 36 }, height: { xs: 44, md: 36 } }}>
      <Icon fontSize="small" />
    </IconButton>
    <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
      {choices.map(({ value, label }) => <MenuItem key={value} role="menuitemradio" aria-checked={preference === value}
        selected={preference === value} onClick={() => { setPreference(value as Preference); setAnchor(null) }}>{tx(label)}</MenuItem>)}
    </Menu>
  </>
}
