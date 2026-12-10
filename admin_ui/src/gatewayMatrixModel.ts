import type { GatewayTool, GatewaySource } from './adminApi'

export type MatrixAccess = 'all' | 'granted' | 'ungranted' | 'review'
export type MatrixFilters = {
  query: string
  sourceId: string
  profile: string
  access: MatrixAccess
}
export type ToolGroup = {
  id: string
  enabled: boolean
  status: string
  tools: GatewayTool[]
}

/** Reject late preview responses after filters change, including within one request. */
export function createBulkPreviewGuard() {
  let revision = 0
  return {
    begin: () => ++revision,
    invalidate: () => { revision += 1 },
    accepts: (issued: number) => issued === revision,
  }
}

export function updatedGrants(grants: readonly string[], profile: string, enabled: boolean): string[] {
  const next = new Set(grants)
  if (enabled) next.add(profile)
  else next.delete(profile)
  return [...next].sort()
}

export function groupGatewayTools(
  tools: readonly GatewayTool[],
  sources: readonly GatewaySource[],
  filters: MatrixFilters,
): ToolGroup[] {
  const query = filters.query.trim().toLocaleLowerCase()
  const sourceById = new Map(sources.map(source => [source.id, source]))
  const filtered = tools.filter(tool => {
    if (filters.sourceId !== 'all' && tool.source_id !== filters.sourceId) return false
    if (filters.profile !== 'all' && !tool.grants.includes(filters.profile)) return false
    if (filters.access === 'granted' && tool.grants.length === 0) return false
    if (filters.access === 'ungranted' && tool.grants.length !== 0) return false
    if (filters.access === 'review' && tool.status !== 'review') return false
    if (!query) return true
    return [tool.public_name, tool.title || '', tool.id, tool.description, tool.effects, tool.source_id]
      .some(value => value.toLocaleLowerCase().includes(query))
  })
  const groups = new Map<string, ToolGroup>()
  for (const tool of filtered) {
    const source = sourceById.get(tool.source_id)
    let group = groups.get(tool.source_id)
    if (!group) {
      group = {
        id: tool.source_id,
        enabled: source?.enabled ?? tool.source_enabled,
        status: source?.status ?? tool.source_status,
        tools: [],
      }
      groups.set(tool.source_id, group)
    }
    group.tools.push(tool)
  }
  return [...groups.values()]
    .sort((a, b) => a.id.localeCompare(b.id))
    .map(group => ({ ...group, tools: group.tools.sort((a, b) => a.public_name.localeCompare(b.public_name)) }))
}

/** Registry eligibility, independent of cached health or client authentication. */
export function isToolAvailable(tool: Pick<GatewayTool, 'executable_profiles'>): boolean {
  return tool.executable_profiles.length > 0
}

export function grantLabel(tool: Pick<GatewayTool, 'grants' | 'executable_profiles'>, profile: string): string {
  return !tool.grants.includes(profile) ? 'Off' : tool.executable_profiles.includes(profile) ? 'On' : 'On · Blocked'
}

/** Explicit selection only; no implicit mutation of the current filter results. */
export function toggleSelectedIds(current: readonly string[], ids: readonly string[], select: boolean): string[] {
  const next = new Set(current)
  for (const id of ids) {
    if (select) next.add(id)
    else next.delete(id)
  }
  return [...next].sort()
}

export function visibleSelectionIds(groups: readonly ToolGroup[]): string[] {
  return groups.flatMap(group => group.tools.map(tool => tool.id))
}

export function toolAccessCounts(tools: readonly GatewayTool[]) {
  return {
    review: tools.filter(tool => tool.status === 'review').length,
    ungranted: tools.filter(tool => tool.grants.length === 0).length,
  }
}

/** The list begins with no expanded source groups; expansion is explicit. */
export function isGroupExpanded(expandedIds: readonly string[], sourceId: string): boolean {
  return expandedIds.includes(sourceId)
}

export function toggleGroupExpanded(expandedIds: readonly string[], sourceId: string): string[] {
  return isGroupExpanded(expandedIds, sourceId)
    ? expandedIds.filter(id => id !== sourceId)
    : [...expandedIds, sourceId]
}
