import { Box, Stack, Typography } from '@mui/material'
import { ExtensionRounded, YouTube, ShowChartRounded } from '@mui/icons-material'
import type { HostRecipe } from './adminApi'
import { recipeName, recipeText } from './hostViewModel'

export function HostIdentity({ id, recipe, description = false }: { id: string; recipe?: HostRecipe | null; description?: boolean }) {
  const icon = recipeText(recipe, 'icon')
  const name = recipeName(recipe, id)
  const Icon = icon === 'youtube' ? YouTube : icon === 'finance' ? ShowChartRounded : ExtensionRounded
  return <Stack direction="row" spacing={1.5} alignItems="center" sx={{ minWidth: 0 }}>
    <Box sx={{ width: 36, height: 36, borderRadius: 1.5, flexShrink: 0, display: 'grid', placeItems: 'center', bgcolor: 'action.hover', color: icon === 'youtube' ? 'error.main' : icon === 'finance' ? 'success.main' : 'text.secondary' }}>
      <Icon fontSize="small" />
    </Box>
    <Box sx={{ minWidth: 0, overflowWrap: 'anywhere' }}>
      <Typography fontWeight={600}>{name}</Typography>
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
