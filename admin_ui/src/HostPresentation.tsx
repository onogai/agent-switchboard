import { Box, Stack, Typography } from '@mui/material'
import { ExtensionRounded, YouTube, ShowChartRounded } from '@mui/icons-material'
import type { HostRecipe } from './adminApi'
import { recipeName, recipeText } from './hostViewModel'

// Match Gateway's outlined lists, compact rows and muted header surface.
export const hostListSx = { overflow:'hidden', bgcolor:'background.paper', minWidth:0 } as const
export const hostHeaderSx = { px:1.5, py:0.75, bgcolor:'action.hover', color:'text.secondary', borderBottom:1, borderColor:'divider' } as const
export const hostRowSx = { px:1.5, py:0.75, minHeight:{sm:46}, minWidth:0, borderBottom:1, borderColor:'divider', '&:last-child':{borderBottom:0}, '&:hover':{bgcolor:'action.hover'} } as const

export function HostIdentity({ id, recipe, description = false }: { id: string; recipe?: HostRecipe | null; description?: boolean }) {
  const icon = recipeText(recipe, 'icon')
  const name = recipeName(recipe, id)
  const Icon = icon === 'youtube' ? YouTube : icon === 'finance' ? ShowChartRounded : ExtensionRounded
  return <Stack direction="row" spacing={1} alignItems="center" sx={{ minWidth: 0 }}>
    <Box sx={{ width: 24, height: 24, borderRadius: 1, flexShrink: 0, display: 'grid', placeItems: 'center', bgcolor: 'action.hover', color: icon === 'youtube' ? 'error.main' : icon === 'finance' ? 'success.main' : 'text.secondary' }}>
      <Icon fontSize="small" />
    </Box>
    <Box sx={{ minWidth: 0, overflowWrap: 'anywhere' }}>
      <Typography variant="body2" fontWeight={700} sx={{lineHeight:1.35}}>{name}</Typography>
      {name !== id && <Typography variant="caption" color="text.secondary">{id}</Typography>}
      {description && <Typography variant="body2" color="text.secondary">{recipeText(recipe, 'description')}</Typography>}
    </Box>
  </Stack>
}
export function HostRawDetails({ value }: { value: unknown }) {
  return <Box component="pre" sx={{ fontSize: 12, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', p: 1.5, bgcolor: 'action.hover', borderRadius: 1, maxHeight: 420, overflow: 'auto' }}>
    {typeof value === 'string' ? value : JSON.stringify(value, null, 2)}
  </Box>
}
