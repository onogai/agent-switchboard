import { Alert, Box, CircularProgress } from '@mui/material'

export function ErrorNotice({ error }: { error: unknown }) {
  return <Alert severity="error" sx={{ my: 2 }}>{error instanceof Error ? error.message : String(error)}</Alert>
}

export function Loading() { return <Box sx={{ display: 'flex', justifyContent: 'center', p: 8 }}><CircularProgress /></Box> }

