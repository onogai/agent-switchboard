import { useState } from 'react'
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Stack, TextField, Typography } from '@mui/material'
import { adminApi, type GatewayTool } from './adminApi'
import { ErrorNotice } from './AdminNotices'

export function GatewayVariantDialog({ variant, onClose, onSaved }: {
  variant: GatewayTool
  onClose: () => void
  onSaved: (notice: string) => void
}) {
  const [variantName, setVariantName] = useState('')
  const [variantDescription, setVariantDescription] = useState('')
  const [variantSchema, setVariantSchema] = useState(() => JSON.stringify(variant.input_schema, null, 2))
  const [variantArgs, setVariantArgs] = useState('{}')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const saveVariant = async () => {
    setBusy(true); setError(null)
    try {
      await adminApi.createVariant(variant.id, {
        public_name: variantName.trim(), description: variantDescription,
        input_schema: JSON.parse(variantSchema), fixed_args: JSON.parse(variantArgs),
      })
      onSaved('Variant created without grants. Assign a profile after reviewing it.')
    } catch (failure) { setError(failure) } finally { setBusy(false) }
  }
  return <Dialog open onClose={onClose} fullWidth maxWidth="md"><DialogTitle>Restricted variant {variant.public_name}</DialogTitle><DialogContent><Stack spacing={2} sx={{ pt: 1 }}><Typography color="text.secondary">Gateway injects fixed arguments; agents cannot change them. Remove those fields from the public input schema.</Typography><TextField label="Public name" value={variantName} onChange={e => setVariantName(e.target.value)} /><TextField label="Description" multiline minRows={2} value={variantDescription} onChange={e => setVariantDescription(e.target.value)} /><TextField label="Public input schema (JSON)" multiline minRows={5} value={variantSchema} onChange={e => setVariantSchema(e.target.value)} InputProps={{ sx: { fontFamily: 'monospace' } }} /><TextField label="Fixed arguments (JSON)" multiline minRows={3} value={variantArgs} onChange={e => setVariantArgs(e.target.value)} InputProps={{ sx: { fontFamily: 'monospace' } }} />{error !== null && <ErrorNotice error={error} />}</Stack></DialogContent><DialogActions><Button onClick={onClose}>Cancel</Button><Button variant="contained" disabled={busy || !variantName} onClick={saveVariant}>Create</Button></DialogActions></Dialog>
}
