export type Scope = { hours: number; source_id: string; tool_id: string; profile: string }
export type FixedScope = { source_id?: string; tool_id?: string; task_id?: string }
export type CallStatus = '' | 'success' | 'error' | 'cancelled'
export type CallSelection = { status: CallStatus; correlation_id: string; offset: number }
export type AnalyticsSelection = { grouping: 'mcp' | 'tool'; sort: string; direction: Direction; offset: number }
export type ExecutionsSelection = { sort: string; direction: Direction; offset: number; correlation_id: string; detailOffset: number }
export type Direction = 'asc' | 'desc'
export type View = 'analytics' | 'executions' | 'calls'
export const PAGE_SIZE = 50
export const defaultScope = (fixed: FixedScope = {}): Scope => ({ hours: fixed.task_id ? 720 : 24,
  source_id: fixed.source_id || fixed.tool_id?.split('/')[0] || '', tool_id: fixed.tool_id || '', profile: '' })
export const defaultCalls = (fixed: FixedScope = {}): CallSelection => ({ status: '', correlation_id: fixed.task_id || '', offset: 0 })
export const defaultAnalytics: AnalyticsSelection = { grouping: 'mcp', sort: 'observed_calls', direction: 'desc', offset: 0 }
export const defaultExecutions: ExecutionsSelection = { sort: 'last_started_at', direction: 'desc', offset: 0, correlation_id: '', detailOffset: 0 }
export const validCorrelation = (id: string) => !id || /^[a-f0-9]{32}$/.test(id)
export const changeScope = (scope: Scope, patch: Partial<Scope>, fixed: FixedScope = {}): Scope => {
  const next = { ...scope, ...patch }
  if (patch.source_id !== undefined && patch.source_id !== scope.source_id && patch.tool_id === undefined) next.tool_id = ''
  if (fixed.source_id) next.source_id = fixed.source_id
  if (fixed.tool_id) { next.tool_id = fixed.tool_id; next.source_id = fixed.source_id || fixed.tool_id.split('/')[0] }
  return next
}
export const nextSort = <T extends { sort: string; direction: Direction; offset: number }>(selection: T, sort: string): T =>
  ({ ...selection, sort, direction: selection.sort === sort && selection.direction === 'desc' ? 'asc' : 'desc', offset: 0 })
export const previousOffset = (offset: number) => Math.max(0, offset - PAGE_SIZE)
export const drilldownScope = (scope: Scope, source_id: string, tool_id = ''): Scope => ({ ...scope, source_id, tool_id })
