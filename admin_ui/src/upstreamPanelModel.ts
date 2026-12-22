import type { GatewaySource, GatewayTool } from './adminApi'
import { isToolAvailable } from './gatewayMatrixModel.ts'

export type UpstreamFilter = 'all' | 'attention' | 'review' | 'ungranted' | 'online' | 'disabled'

export type UpstreamItem = {
  source: GatewaySource
  endpoint: string
  total: number
  active: number
  review: number
  granted: number
  ungranted: number
  available: number
  searchableTools: string[]
  requiresAttention: boolean
}

export function upstreamEndpoint(source: GatewaySource): string {
  if (!source.url) return 'Built-in · local'
  try {
    const url = new URL(source.url)
    return url.host || 'Endpoint unspecified'
  } catch {
    return 'Endpoint configured'
  }
}

export function upstreamItems(
  sources: readonly GatewaySource[],
  tools: readonly GatewayTool[],
): UpstreamItem[] {
  const bySource = new Map<string, GatewayTool[]>()
  for (const tool of tools) {
    const items = bySource.get(tool.source_id) || []
    items.push(tool)
    bySource.set(tool.source_id, items)
  }
  return sources.map(source => {
    const owned = bySource.get(source.id) || []
    // Health is diagnostic; an active, granted tool can attempt a call even
    // after the last connectivity probe failed.
    const active = owned.filter(tool => tool.status === 'active').length
    const review = owned.filter(tool => tool.status === 'review').length
    return {
      source,
      endpoint: upstreamEndpoint(source),
      total: owned.length,
      active,
      review,
      granted: owned.filter(tool => tool.grants.length > 0).length,
      ungranted: owned.filter(tool => tool.status === 'active' && tool.grants.length === 0).length,
      searchableTools: owned.flatMap(tool => [tool.public_name || '', tool.id, tool.description || '']),
      available: owned.filter(isToolAvailable).length,
      requiresAttention: Boolean(source.enabled && source.status !== 'online') || review > 0,
    }
  }).sort((a, b) => {
    // Built-in control and installed add-ons stay above external upstreams.
    // Only host-registered provenance counts; a matching source name is not enough.
    const pin = (source: GatewaySource) => source.id === 'switchboard' ? 0
      : source.addon ? 1 : 2
    const pinned = pin(a.source) - pin(b.source)
    if (pinned) return pinned
    const rank = (item: UpstreamItem) => !item.source.enabled ? 3
      : item.source.status !== 'online' ? 0
        : item.review ? 1 : 2
    return rank(a) - rank(b) || a.source.id.localeCompare(b.source.id)
  })
}

export function visibleUpstreams(items: readonly UpstreamItem[], search: string, filter: UpstreamFilter): UpstreamItem[] {
  const query = search.trim().toLocaleLowerCase()
  return items.filter(item => {
    if (filter === 'attention' && !item.requiresAttention) return false
    if (filter === 'review' && item.review === 0) return false
    if (filter === 'ungranted' && item.ungranted === 0) return false
    if (filter === 'online' && (!item.source.enabled || item.source.status !== 'online')) return false
    if (filter === 'disabled' && item.source.enabled) return false
    return !query || [item.source.id, item.source.label || item.source.id, item.endpoint,
      item.source.auth_type, ...item.searchableTools]
      .some(value => value.toLocaleLowerCase().includes(query))
  })
}

/** Disable explicit discovery during Retry-After without treating stale offline as a block. */
export function isRefreshBlocked(
  source: Pick<GatewaySource, 'enabled' | 'status' | 'retry_after'>,
  now = Date.now(),
): boolean {
  if (!source.enabled) return true
  if (source.status !== 'rate_limited' || !source.retry_after) return false
  const deadline = Date.parse(source.retry_after)
  return Number.isFinite(deadline) && deadline > now
}

/** Opening a second MCP collapses the previously expanded workspace. */
export function nextExpandedMcp(current: string | null, clicked: string): string | null {
  return current === clicked ? null : clicked
}
