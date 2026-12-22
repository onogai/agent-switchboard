import type { GatewayTool } from './adminApi'

export type ToolMetadataDraft = {
  public_name: string
  title: string
  description: string
  effects: string
  aliases: string
}
export type ToolContractDraft = {
  input_schema: string
  output_schema: string
  annotations: string
  meta: string
}

export const toolMetadataDraft = (tool: GatewayTool): ToolMetadataDraft => ({
  public_name: tool.public_name,
  title: tool.title || '',
  description: tool.description,
  effects: tool.effects,
  aliases: tool.aliases.join(', '),
})

export const toolContractDraft = (tool: GatewayTool): ToolContractDraft => ({
  input_schema: JSON.stringify(tool.input_schema, null, 2),
  output_schema: JSON.stringify(tool.output_schema, null, 2),
  annotations: JSON.stringify(tool.annotations, null, 2),
  meta: JSON.stringify(tool.meta, null, 2),
})

export function metadataChanges(tool: GatewayTool, draft: ToolMetadataDraft) {
  const changes: Record<string, unknown> = {}
  if (draft.public_name.trim() !== tool.public_name) changes.public_name = draft.public_name.trim()
  if ((draft.title.trim() || null) !== tool.title) changes.title = draft.title.trim() || null
  if (draft.description !== tool.description) changes.description = draft.description
  if (draft.effects !== tool.effects) changes.effects = draft.effects
  const aliases = [...new Set(draft.aliases.split(',').map(value => value.trim()).filter(Boolean))]
  if (JSON.stringify(aliases) !== JSON.stringify(tool.aliases)) changes.aliases = aliases
  return changes
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  if (value !== null && typeof value === 'object') {
    return '{' + Object.entries(value).sort(([a], [b]) => a.localeCompare(b))
      .map(([key, item]) => JSON.stringify(key) + ':' + canonical(item)).join(',') + '}'
  }
  return JSON.stringify(value)
}

const schemaFields = ['input_schema', 'output_schema', 'annotations', 'meta'] as const
export function contractChanges(tool: GatewayTool, draft: ToolContractDraft): Record<string, unknown> {
  const changes: Record<string, unknown> = {}
  for (const field of schemaFields) {
    // Validate only fields the administrator actually edited.
    if (draft[field].trim() === JSON.stringify(tool[field], null, 2)) continue
    let value: unknown
    try {
      value = JSON.parse(draft[field])
    } catch {
      throw new Error(`Field ${field}: invalid JSON`)
    }
    if (value !== null && (typeof value !== 'object' || Array.isArray(value))) {
      throw new Error(`Field ${field}: expected a JSON object or null`)
    }
    if (field === 'input_schema' &&
        (!value || Array.isArray(value) || (value as Record<string, unknown>).type !== 'object')) {
      throw new Error('input_schema must be a JSON Schema object (type: object)')
    }
    if (canonical(value) !== canonical(tool[field])) changes[field] = value
  }
  return changes
}

export const observedContract = (tool: GatewayTool) => ({
  input_schema: tool.observed?.inputSchema ?? null,
  output_schema: tool.observed?.outputSchema ?? null,
  annotations: tool.observed?.annotations ?? null,
  // The upstream meta is informational; server-side adopt only syncs
  // inputSchema, outputSchema and annotations.
})

export function contractDifferences(tool: GatewayTool): string[] {
  const observed = observedContract(tool)
  return (['input_schema', 'output_schema', 'annotations'] as const)
    .filter(field => canonical(tool[field]) !== canonical(observed[field]))
}

/** Summarize the actual public-to-observed schema differences, without guessing tool behaviour. */
export function approvalChanges(tool: GatewayTool): string[] {
  if (tool.parent_id) return []
  const observed = observedContract(tool)
  const before = tool.input_schema
  const after = observed.input_schema as Record<string, unknown> | null
  const properties = (schema: Record<string, unknown> | null) =>
    (schema?.properties && typeof schema.properties === 'object' && !Array.isArray(schema.properties)
      ? schema.properties : {}) as Record<string, unknown>
  const required = (schema: Record<string, unknown> | null) =>
    new Set(Array.isArray(schema?.required) ? schema.required.filter(value => typeof value === 'string') : [])
  const oldProps = properties(before), newProps = properties(after)
  const oldRequired = required(before), newRequired = required(after)
  const changes: string[] = []
  for (const name of Object.keys(newProps)) {
    if (!Object.hasOwn(oldProps, name)) changes.push(newRequired.has(name)
      ? 'Added required parameter: ' + name : 'Added optional parameter: ' + name)
    else {
      if (oldRequired.has(name) !== newRequired.has(name)) changes.push(newRequired.has(name)
        ? 'Parameter now required: ' + name : 'Parameter now optional: ' + name)
      if (canonical(oldProps[name]) !== canonical(newProps[name])) changes.push('Changed parameter: ' + name)
    }
  }
  for (const name of Object.keys(oldProps)) {
    if (!Object.hasOwn(newProps, name)) changes.push('Removed parameter: ' + name)
  }
  const other = (schema: Record<string, unknown> | null) => Object.fromEntries(
    Object.entries(schema || {}).filter(([key]) => key !== 'properties' && key !== 'required'))
  if (canonical(other(before)) !== canonical(other(after)) ||
      (contractDifferences(tool).includes('input_schema') && !changes.length))
    changes.push('Request format changed')
  if (contractDifferences(tool).includes('output_schema')) changes.push('Response format changed')
  const oldAnnotations = tool.annotations || {}
  const newAnnotations = (observed.annotations || {}) as Record<string, unknown>
  if (contractDifferences(tool).includes('annotations')) {
    if (oldAnnotations.readOnlyHint === true && newAnnotations.readOnlyHint !== true)
      changes.push('No longer declares read-only access')
    else if (oldAnnotations.readOnlyHint !== true && newAnnotations.readOnlyHint === true)
      changes.push('Now declares read-only access')
    if (oldAnnotations.destructiveHint !== true && newAnnotations.destructiveHint === true)
      changes.push('Now declares potentially destructive actions')
    if (oldAnnotations.openWorldHint !== true && newAnnotations.openWorldHint === true)
      changes.push('Now declares external interactions')
    changes.push('Tool behaviour annotations changed')
  }
  const priority = (change: string) =>
    /^(No longer declares|Now declares|Tool behaviour)/.test(change) ? 0 :
      /^(Removed parameter|Added required parameter|Parameter now required)/.test(change) ? 1 :
        change === 'Response format changed' ? 3 : 2
  return changes.sort((a, b) => priority(a) - priority(b))
}

/** Show the latest upstream description without replacing the saved public description. */
export function approvalDescription(tool: GatewayTool): { description: string; differs: boolean } {
  const incoming = tool.observed?.description
  if (!tool.parent_id && typeof incoming === 'string' && incoming.trim() && incoming !== tool.description)
    return { description: incoming, differs: true }
  return { description: tool.description, differs: false }
}

/** Consume a URL tool link once; refetches must not reopen a dismissed dialog. */
export function consumeToolLink(handled: string | null, link: string | null, resolved: boolean) {
  if (link === null) return { handled: null, open: false }
  if (link === handled || !resolved) return { handled, open: false }
  return { handled: link, open: true }
}
