import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Paper, Stack, TextField, Typography } from '@mui/material'
import { ExpandMoreRounded } from '@mui/icons-material'
import { adminApi, type HostRecipe } from './adminApi'
import { HostIdentity, hostListSx, hostRowSx, hostHeaderSx } from './HostPresentation'
import { recipeText, validHostId } from './hostViewModel'
import bundled from './hostBundledRecipes.json'

const example: HostRecipe = { repository: 'https://github.com/owner/repository.git', commit: '', recipe: 'python-project', transport: 'stdio', command: ['server'] }
const json = (value: HostRecipe) => JSON.stringify(value, null, 2)
const parse = (value: string): HostRecipe => {
  const parsed = JSON.parse(value)
  if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('Expected recipe JSON object')
  return parsed
}
type Editor = { id: string; originalId?: string; raw: string; mode: 'fields' | 'json' }
export function HostRecipesPanel({ recipes, onInstall, installEnabled }: { recipes: Record<string, HostRecipe>; onInstall: (id: string) => void; installEnabled: boolean }) {
  const client = useQueryClient()
  const [editor, setEditor] = useState<Editor | null>(null)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [feedback, setFeedback] = useState('')
  const [parseError, setParseError] = useState('')
  const refresh = () => client.invalidateQueries({ queryKey: ['host-recipes'] })
  const save = useMutation({ mutationFn: (input: Editor) => adminApi.hostRecipePut(input.id, parse(input.raw), !input.originalId),
    onSuccess: async () => { setEditor(null); setFeedback('Recipe saved.'); await refresh() } })
  const remove = useMutation({ mutationFn: adminApi.hostRecipeDelete, onSuccess: async () => { setDeleting(null); setFeedback('Recipe deleted. Existing installations are unchanged.'); await refresh() } })
  const add = useMutation({ mutationFn: (id: keyof typeof bundled) => adminApi.hostRecipePut(id, bundled[id], true),
    onSuccess: async () => { setFeedback('Recipe imported.'); await refresh() }, onError: () => { void refresh() } })
  const busy = save.isPending || remove.isPending || add.isPending
  const open = (id?: string) => {
    save.reset(); setParseError(''); setFeedback('')
    setEditor({ id: id || '', originalId: id, raw: json(id ? recipes[id] : example), mode: 'fields' })
  }
  let importedId = ''
  if (editor?.mode === 'json') {
    try { importedId = recipeText(parse(editor.raw), 'id') } catch { /* incomplete import */ }
  }
  let value: HostRecipe = {}
  if (editor?.mode === 'fields') value = parse(editor.raw)
  const field = (key: string, text: string) => {
    if (!editor) return
    const next = { ...value }
    if (!text && ['display_name', 'description', 'icon'].includes(key)) delete next[key]
    else next[key] = text
    setEditor({ ...editor, raw: json(next) })
  }
  const advanced = { ...value }
  for (const key of ['id', 'display_name', 'description', 'icon', 'repository', 'commit']) delete advanced[key]
  const [advancedRaw, setAdvancedRaw] = useState<string | null>(null)
  const clearAdvanced = () => { setAdvancedRaw(null); setParseError('') }
  const resolvedEditor = () => {
    if (!editor) return null
    if (editor.mode === 'json') return { ...editor, id: editor.id || importedId }
    if (advancedRaw === null) return editor
    const execution = parse(advancedRaw)
    // Keep ordinary fields authoritative when editing only execution details.
    const ordinary = Object.fromEntries(Object.entries(value).filter(([key]) => ['id', 'display_name', 'description', 'icon', 'repository', 'commit'].includes(key)))
    for (const key of ['id', 'display_name', 'description', 'icon', 'repository', 'commit']) delete execution[key]
    return { ...editor, raw: json({ ...execution, ...ordinary }) }
  }
  const switchMode = () => {
    if (!editor) return
    try {
      const current = resolvedEditor()!
      const parsed = parse(current.raw)
      setEditor({ ...current, id: current.id || recipeText(parsed, 'id'), raw: json(parsed), mode: current.mode === 'json' ? 'fields' : 'json' })
      clearAdvanced()
    } catch (error) { setParseError(String(error)) }
  }
  const submit = () => {
    try {
      const current = resolvedEditor()
      if (current) { setParseError(''); save.mutate(current) }
    } catch (error) { setParseError(String(error)) }
  }
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
      <Typography variant="h6" sx={{ flex: 1 }}>Recipe catalog</Typography>
      <Button size="small" disabled={busy} onClick={() => { clearAdvanced(); open(); setEditor({ id: '', raw: json(example), mode: 'json' }) }}>Import JSON</Button>
      <Button size="small" variant="outlined" disabled={busy} onClick={() => { clearAdvanced(); open() }}>New recipe</Button>
    </Stack>
    {feedback && <Alert severity="success" onClose={() => setFeedback('')}>{feedback}</Alert>}
    {add.error && <Alert severity="error" onClose={() => add.reset()}>{add.error.message}</Alert>}
    <Paper variant="outlined" sx={hostListSx}>
      {Object.entries(recipes).map(([id, recipe]) => <Box key={id} data-testid={'host-recipe-' + id} sx={hostRowSx}>
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }}>
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <HostIdentity id={id} recipe={recipe} description />
            <Typography variant="caption" color="text.secondary" sx={{ ml: 4, overflowWrap: 'anywhere', display: 'block' }}>{recipeText(recipe, 'repository')}</Typography>
          </Box>
          <Stack direction="row" spacing={.5} useFlexGap flexWrap="wrap">
            <Button size="small" variant="contained" disabled={!installEnabled || busy} onClick={() => onInstall(id)}>Install</Button>
            <Button size="small" disabled={busy} onClick={() => { clearAdvanced(); open(id) }}>Edit</Button>
            <Button size="small" color="error" disabled={busy} onClick={() => { remove.reset(); setDeleting(id) }}>Delete</Button>
          </Stack>
        </Stack>
      </Box>)}
      {!Object.keys(recipes).length && <Box sx={{ p: 2 }}><Typography color="text.secondary">No saved recipes. Import a tested recipe below or add your own.</Typography></Box>}
    </Paper>
    {Object.keys(bundled).some(id => !Object.hasOwn(recipes, id)) && <Stack spacing={1}>
      <Paper variant="outlined" sx={hostListSx}>
      <Box sx={hostHeaderSx}><Typography variant="caption" fontWeight={600}>Tested recipes</Typography></Box>
      {Object.entries(bundled).filter(([id]) => !Object.hasOwn(recipes, id)).map(([id, recipe]) =>
        <Box key={id} data-testid={'host-bundled-' + id} sx={hostRowSx}>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }}>
            <Box sx={{ flex: 1, minWidth: 0 }}><HostIdentity id={id} recipe={recipe} description /></Box>
            <Button size="small" disabled={busy} onClick={() => add.mutate(id as keyof typeof bundled)}>{add.isPending && add.variables === id ? 'Importing…' : 'Import recipe'}</Button>
          </Stack>
        </Box>)}
      </Paper>
      <Typography variant="caption" color="text.secondary">Import saves a pinned recipe without installing or replacing an existing recipe.</Typography>
    </Stack>}
    <Dialog open={!!editor} onClose={() => !save.isPending && setEditor(null)} fullWidth maxWidth="sm">
      <DialogTitle>{editor?.originalId ? 'Edit recipe' : 'New recipe'}</DialogTitle>
      {editor && <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <TextField label="Recipe ID" value={editor.id} placeholder={importedId || undefined} disabled={!!editor.originalId || save.isPending} error={!!editor.id && !validHostId(editor.id)} helperText="Lowercase letters and digits; start with a letter." onChange={event => setEditor({ ...editor, id: event.target.value })} />
          {editor.mode === 'fields' ? <>
            <TextField label="Display name" value={recipeText(value, 'display_name')} onChange={event => field('display_name', event.target.value)} />
            <TextField label="Description" value={recipeText(value, 'description')} onChange={event => field('description', event.target.value)} />
            <TextField select label="Icon" value={recipeText(value, 'icon')} onChange={event => field('icon', event.target.value)}>
              {recipeText(value, 'icon') && !['youtube', 'finance'].includes(recipeText(value, 'icon')) && <MenuItem value={recipeText(value, 'icon')}>{recipeText(value, 'icon')}</MenuItem>}
              <MenuItem value="">Generic MCP</MenuItem><MenuItem value="youtube">YouTube</MenuItem><MenuItem value="finance">Finance</MenuItem>
            </TextField>
            <TextField label="Repository" value={recipeText(value, 'repository')} onChange={event => field('repository', event.target.value)} />
            <TextField label="Pinned commit" value={recipeText(value, 'commit')} onChange={event => field('commit', event.target.value)} helperText="Exact 40-character Git commit SHA." />
            <Accordion variant="outlined" disableGutters><AccordionSummary expandIcon={<ExpandMoreRounded />}>Execution details</AccordionSummary><AccordionDetails>
              <TextField label="Execution JSON" multiline minRows={6} fullWidth value={advancedRaw ?? json(advanced)} onChange={event => setAdvancedRaw(event.target.value)} inputProps={{ style: { fontFamily: 'monospace' } }} />
            </AccordionDetails></Accordion>
          </> : <TextField label="Recipe JSON" multiline minRows={10} value={editor.raw} onChange={event => setEditor({ ...editor, raw: event.target.value })} inputProps={{ style: { fontFamily: 'monospace' } }} helperText="Paste or copy complete recipe JSON. Use public repositories and no private credentials." />}
          <Button size="small" onClick={switchMode} disabled={save.isPending}>{editor.mode === 'json' ? 'Edit fields' : 'Import / export JSON'}</Button>
          {parseError && <Alert severity="error">{parseError}</Alert>}
          {save.error && <Alert severity="error">{save.error.message}</Alert>}
        </Stack>
      </DialogContent>}
      <DialogActions><Button disabled={save.isPending} onClick={() => setEditor(null)}>Cancel</Button><Button variant="contained" disabled={!editor || !validHostId(editor.id || importedId) || save.isPending} onClick={submit}>{save.isPending ? 'Saving…' : 'Save'}</Button></DialogActions>
    </Dialog>
    <Dialog open={deleting !== null} onClose={() => !remove.isPending && setDeleting(null)}>
      <DialogTitle>Delete recipe {deleting}?</DialogTitle>
      <DialogContent><Typography>This removes only the saved recipe. Installed MCPs and approved snapshots are unchanged.</Typography>{remove.error && <Alert severity="error">{remove.error.message}</Alert>}</DialogContent>
      <DialogActions><Button disabled={remove.isPending} onClick={() => setDeleting(null)}>Cancel</Button><Button color="error" disabled={remove.isPending} onClick={() => deleting && remove.mutate(deleting)}>Delete</Button></DialogActions>
    </Dialog>
  </Stack>
}
