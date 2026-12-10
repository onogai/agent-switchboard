import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, CardContent, Stack, TextField, Typography } from '@mui/material'
import { adminApi, type HostRecipe } from './adminApi'

const example = { repository: 'https://github.com/owner/repository.git', commit: '', recipe: 'python-project', transport: 'stdio', command: ['server'] }

export function HostRecipesPanel({ recipes }: { recipes: Record<string, HostRecipe> }) {
  const client = useQueryClient()
  const [id, setId] = useState('')
  const [json, setJson] = useState(JSON.stringify(example, null, 2))
  const [deleting, setDeleting] = useState<string | null>(null)
  const refresh = () => { void client.invalidateQueries({ queryKey: ['host-recipes'] }) }
  const save = useMutation({ mutationFn: () => {
    const value = JSON.parse(json)
    if (!value || Array.isArray(value) || typeof value !== 'object') throw new Error('Expected recipe JSON object')
    return adminApi.hostRecipePut(id, value)
  }, onSuccess: refresh })
  const remove = useMutation({ mutationFn: (id: string) => adminApi.hostRecipeDelete(id), onSuccess: () => { setDeleting(null); refresh() } })
  return <Stack spacing={2}>
    <Card><CardContent>
      <Typography variant="h6">Saved recipes</Typography>
      {Object.entries(recipes).map(([key, recipe]) => <Stack direction={{ xs: 'column', sm: 'row' }} key={key} spacing={1} sx={{ py: 1 }}>
        <Typography sx={{ flex: 1 }}>{key}</Typography>
        <Button onClick={() => { setId(key); setJson(JSON.stringify(recipe, null, 2)); save.reset() }}>Edit</Button>
        {deleting === key ? <>
          <Button color="error" disabled={remove.isPending} onClick={() => remove.mutate(key)}>Confirm deletion</Button>
          <Button onClick={() => setDeleting(null)}>Cancel</Button>
        </> : <Button color="error" onClick={() => setDeleting(key)}>Delete</Button>}
      </Stack>)}
      {!Object.keys(recipes).length && <Typography color="text.secondary">No saved recipes.</Typography>}
      {remove.error && <Alert severity="error">{remove.error.message}</Alert>}
    </CardContent></Card>
    <Card><CardContent>
      <Stack spacing={2} component="form" onSubmit={event => { event.preventDefault(); save.mutate() }}>
        <Typography variant="h6">Create or edit recipe</Typography>
        <Typography color="text.secondary" variant="body2">Paste recipe JSON to import it, or copy the editor contents to export it. Use public repositories and no private credentials.</Typography>
        <TextField label="Recipe ID" value={id} onChange={event => setId(event.target.value)} required />
        <TextField label="Recipe JSON" multiline minRows={12} value={json} onChange={event => setJson(event.target.value)} fullWidth inputProps={{ style: { fontFamily: 'monospace' } }} />
        {save.error && <Alert severity="error">{save.error.message}</Alert>}
        {save.isSuccess && <Alert severity="success">Recipe saved.</Alert>}
        <Stack direction="row" spacing={1}>
          <Button variant="contained" type="submit" disabled={save.isPending || !/^[a-z][a-z0-9]{0,31}$/.test(id)}>Save</Button>
          <Button onClick={() => { setId(''); setJson(JSON.stringify(example, null, 2)); save.reset() }}>New recipe</Button>
        </Stack>
      </Stack>
    </CardContent></Card>
  </Stack>
}
