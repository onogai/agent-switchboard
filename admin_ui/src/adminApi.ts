import type { AnalyticsRequest, AnalyticsResult, CallsRequest, CallsResult, ExecutionsRequest, ExecutionsResult } from './activity/contracts'

export type IngressPolicy = {
  require_https: boolean
  allowed_ips: string[] | null
  trusted_proxies: string[]
}
export type OAuthInput = { public_origin: string; client_id: string; allowed_email: string; client_secret?: string }
export type OAuthSettings = Omit<OAuthInput, 'client_secret'> & { configured: boolean; client_secret_configured: boolean }

export type IngressSettings = { policy: IngressPolicy; configured: boolean }

export type AddonPanel = { instance: string; title: string }

export type AdminSession = {
  pin_required: boolean
  authenticated: boolean
  csrf_token: string
}

export type GatewaySource = {
  id: string
  label: string
  revision: number
  kind: string
  http_get_tools?: unknown[]
  url: string | null
  enabled: boolean
  status: string
  checked_at: string | null
  error: string | null
  retry_after: string | null
  auth_type: 'none' | 'bearer'
  auth_configured: boolean
  trusted?: boolean | null
  discovery_mode?: 'direct' | 'catalog'
  capability_description?: string | null
  instructions_override?: string | null
  upstream_instructions?: string | null
  catalog_sizes?: Record<string, { tools: number; bytes: number }>
  addon?: { instance: string; id: string; name: string; icon?: string | null } | null
}

export type GatewayProfile = {
  id: string
  label: string
  enabled: boolean
  public_oauth_enabled: boolean
  private_token_enabled: boolean
}

export type GatewayTool = {
  id: string
  source_id: string
  upstream_name: string
  parent_id: string | null
  public_name: string
  title: string | null
  description: string
  description_override?: string | null
  pinned?: boolean
  effects: string
  effective_effects?: string
  status: string
  approval_status?: string
  present?: boolean
  aliases: string[]
  grants: string[]
  executable_profiles: string[]
  input_schema: Record<string, unknown>
  output_schema: Record<string, unknown> | null
  annotations: Record<string, unknown> | null
  meta: Record<string, unknown> | null
  observed: Record<string, unknown>
  fixed_args: Record<string, unknown>
  source_enabled: boolean
  source_status: string
}

export type BulkOperation = 'approve' | 'assign' | 'revoke' | 'approve_assign'
export type BulkRequest = {
  ids: string[]
  operation: BulkOperation
  profiles: string[]
  adopt_observed?: boolean
}
export type BulkPreview = {
  review_tool?: GatewayTool
  review_safety?: 'read_only' | 'destructive' | 'state_changing' | 'unknown'
  operation: BulkOperation
  profiles: string[]
  snapshot: string
  applied: boolean
  adopt_observed: boolean
  counts: {
    requested: number
    will_change: number
    will_approve: number
    will_adopt: number
    will_assign: number
    will_revoke: number
    unchanged: number
    blocked: number
  }
  blocked: { id: string; reason: string }[]
  changes: { id: string; before: { status: string; grants: string[] }; after: { status: string; grants: string[] }; contract_fields?: string[] }[]
}

export type SourceActivity = {
  source_id: string
  calls_today: number
  errors_today: number
  request_bytes_today: number
  response_bytes_today: number
  last_call_at: string | null
  last_status: string | null
  last_error_kind: string | null
}

export type ActivityFilters = {
  hours: number
  task_id?: string
  source_id?: string
  tool_id?: string
  profile?: string
  status?: string
  offset?: number
}
export type ActivityEvent = {
  id: number; started_at: string; profile: string; tool_id: string; source_id: string; task_id?: string | null
  duration_ms: number; status: string; error_kind: string | null; request_bytes: number | null; response_bytes: number | null
}
export type ActivityResult = {
  summary: { calls: number; errors: number; avg_duration_ms: number | null; request_bytes: number; response_bytes: number }
  events: ActivityEvent[]
  filters: { source_id: string[]; tool_id: string[]; profile: string[] }
  offset: number
}

export type AuditEvent = {
  id: number
  at: string
  actor: string
  action: string
  target: string
  before_json: string | null
  after_json: string | null
}

const root = '/admin/api'
let csrf: string | null = null

export function clearAdminCsrf() { csrf = null }

export class AdminHttpError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(root + path, { credentials: 'same-origin', cache: 'no-store', ...init })
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new AdminHttpError(body.error || `HTTP ${response.status}`, response.status)
  return body as T
}

async function mutate<T>(path: string, method: 'POST' | 'PUT' | 'DELETE', body: object): Promise<T> {
  if (!csrf) csrf = (await request<AdminSession>('/session')).csrf_token
  const send = () => request<T>(path, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf! },
    body: JSON.stringify(body),
  })
  try {
    return await send()
  } catch (error) {
    if (error instanceof Error && error.message.startsWith('Invalid CSRF')) {
      csrf = (await request<AdminSession>('/session')).csrf_token
      return send()
    }
    throw error
  }
}

const toolPath = (id: string) => id.split('/').map(encodeURIComponent).join('/')

export type HostRecipe = Record<string, unknown>
export type HostOperation = {
  id: string; target: string; action: string; status: string; phase: string
  digest: string; outcome: string | null; decided_by: string | null
  decision_current?: boolean
  deployment_committed?: boolean; current_deployment?: boolean; current_deployment_gate?: 'open' | 'closed' | null
  snapshot: { recipe: HostRecipe | null; recipe_id?: string; plan: Record<string, unknown>; expected_revision: number }
}
export type HostInstallation = {
  installation: { id: string; revision: number; installed: number; enabled: number; deferred_operation: string | null }
  deployment: { port: number; http_path: string; committed_version: string | null; gate_closed: number } | null
  recipe?: HostRecipe | null; recipe_id?: string | null; source_error?: string | null
  commit: string | null; endpoint: string | null; source_enabled: boolean | null; source_status: string | null; last_discovery: string | null
}
export type HostLifecycleAction = 'enable' | 'disable' | 'start' | 'stop' | 'restart'
export type HostLifecycleRequest = { id: string; action: HostLifecycleAction; target: string | null; status: string; outcome: string | null }
export type HostRuntimeStatus = {
  activation_requested: boolean
  physical_execution_permitted?: boolean
  physical?: { desired_running: boolean | null; observed: string; observed_at: number | null } | null
  observed: { phase: string; reachable: boolean; busy?: boolean; processes: { id: string; status: string; pid: number | null }[] }
  requests: HostLifecycleRequest[]
}

function activityRead<T>(view: 'analytics' | 'executions' | 'calls', filters: object) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== '') query.set(key, String(value))
  }
  return request<T>('/gateway/activity/' + view + '?' + query.toString())
}

export const adminApi = {
  activityAnalytics: (filters: AnalyticsRequest) => activityRead<AnalyticsResult>('analytics', filters),
  activityExecutions: (filters: ExecutionsRequest) => activityRead<ExecutionsResult>('executions', filters),
  activityCalls: (filters: CallsRequest) => activityRead<CallsResult>('calls', filters),
  hostRecipes: () => request<{ recipes: Record<string, HostRecipe> }>('/host/recipes'),
  hostRecipePut: (id: string, value: HostRecipe, createOnly = false) => mutate<HostRecipe>('/host/recipes/' + encodeURIComponent(id) + (createOnly ? '?create_only=1' : ''), 'PUT', value),
  hostRecipeDelete: (id: string) => mutate<{ deleted: string }>('/host/recipes/' + encodeURIComponent(id), 'DELETE', {}),
  hostInstalled: () => request<{ installations: HostInstallation[] }>('/host/installed'),
  hostRuntime: () => request<HostRuntimeStatus>('/host/runtime'),
  hostLifecycle: (action: HostLifecycleAction, target?: string) => mutate<HostLifecycleRequest>('/host/lifecycle', 'POST', { action, ...(target ? { target } : {}) }),
  hostInspectInstallation: (target: string) => request<HostInstallation>('/host/installed/' + encodeURIComponent(target)),
  hostLogs: (target: string) => request<{ logs: string }>('/host/installed/' + encodeURIComponent(target) + '/logs'),
  hostOperations: () => request<{ operations: HostOperation[] }>('/host/operations'),
  hostOperation: (id: string) => request<HostOperation>('/host/operations/' + encodeURIComponent(id)),
  hostRequest: (value: { action: string; target: string; recipe_id?: string }) => mutate<HostOperation>('/host/operations', 'POST', value),
  hostDecision: (operation: HostOperation, approve: boolean) => mutate<HostOperation>(
    '/host/operations/' + encodeURIComponent(operation.id) + '/decision', 'POST', { digest: operation.digest, approve }),
  session: () => request<AdminSession>('/session'),
  addonPanels: () => request<{ panels: AddonPanel[] }>('/addon-ui'),
  login: (pin: string) => mutate<AdminSession>('/login', 'POST', { pin }),
  logout: () => mutate<{ authenticated: false }>('/logout', 'POST', {}),
  changePin: (value: { current_pin?: string; new_pin: string | null; confirm?: boolean }) =>
    mutate<{ pin_required: boolean; authenticated: false }>('/security/pin', 'POST', value),
  ingressPolicy: () => request<IngressSettings>('/security/ingress'),
  setIngressPolicy: (value: IngressPolicy) =>
    mutate<IngressSettings>('/security/ingress', 'PUT', value),
  gatewaySettings: () => request<{ protocol_debug_enabled: boolean }>('/gateway/settings'),
  setGatewaySettings: (value: { protocol_debug_enabled: boolean }) =>
    mutate<{ protocol_debug_enabled: boolean }>('/gateway/settings', 'PUT', value),
  oauthSettings: () => request<OAuthSettings>('/gateway/oauth'),
  setOAuth: (value: OAuthInput) => mutate<OAuthSettings>('/gateway/oauth', 'PUT', value),
  profiles: () => request<{ profiles: GatewayProfile[] }>('/gateway/profiles'),
  createProfile: (value: { id: string; label: string }) =>
    mutate<GatewayProfile>('/gateway/profiles', 'POST', value),
  setProfile: (id: string, value: { label?: string; enabled?: boolean; public_oauth_enabled?: boolean; private_token_enabled?: boolean }) =>
    mutate<GatewayProfile>(`/gateway/profiles/${encodeURIComponent(id)}`, 'PUT', value),
  deleteProfile: (id: string) =>
    mutate<{ id: string; deleted: true; grants_removed: number }>(`/gateway/profiles/${encodeURIComponent(id)}/delete`, 'POST', {}),
  sources: () => request<{ sources: GatewaySource[] }>('/gateway/sources'),
  setSource: (id: string, value: { kind?: string; http_get_tools?: unknown[]; enabled?: boolean; url?: string; label?: string; auth_type?: 'none' | 'bearer'; bearer_token?: string; discovery_mode?: 'direct' | 'catalog'; instructions_override?: string | null; capability_description?: string | null; trusted?: boolean | null }) =>
    mutate<GatewaySource>(`/gateway/sources/${encodeURIComponent(id)}`, 'PUT', value),
  deleteSource: (id: string, revision: number) =>
    mutate<{ id: string; deleted: true; tools_removed: number; grants_removed: number }>(
      `/gateway/sources/${encodeURIComponent(id)}/delete`, 'POST',
      { expected_revision: revision, confirm: true }),
  testSource: (id: string) =>
    mutate<{ source_id: string; status: string; error: string | null; retry_after: string | null }>(
      `/gateway/sources/${encodeURIComponent(id)}/test`, 'POST', {}),
  refreshSourceTools: (id: string) =>
    mutate<GatewaySource>(`/gateway/sources/${encodeURIComponent(id)}/refresh`, 'POST', {}),
  tools: () => request<{ tools: GatewayTool[] }>('/gateway/tools'),
  bulkPreview: (value: BulkRequest & { include_review_tool?: boolean }) => mutate<BulkPreview>('/gateway/tools/bulk/preview', 'POST', value),
  bulkApply: (value: BulkRequest & { snapshot: string; confirm: true }) =>
    mutate<BulkPreview>('/gateway/tools/bulk/apply', 'POST', value),
  setGrant: (toolId: string, profileId: string, enabled: boolean) =>
    mutate<{ tool_id: string; profile_id: string; enabled: boolean; contract_status: string }>('/gateway/tools/grant', 'POST', { tool_id: toolId, profile_id: profileId, enabled }),
  setTool: (id: string, value: object) =>
    mutate<GatewayTool>(`/gateway/tools/${toolPath(id)}`, 'PUT', value),
  createVariant: (id: string, value: object) =>
    mutate<GatewayTool>(`/gateway/tools/${toolPath(id)}/variants`, 'POST', value),
  sourceActivity: () => {
    const midnight = new Date()
    midnight.setHours(0, 0, 0, 0)
    const query = new URLSearchParams({ day_start: midnight.toISOString() })
    return request<{ sources: SourceActivity[] }>('/gateway/activity/sources?' + query.toString())
  },
  activity: (filters: ActivityFilters) => {
    const query = new URLSearchParams()
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== '') query.set(key, String(value))
    }
    return request<ActivityResult>('/gateway/activity?' + query.toString())
  },
  audit: () => request<{ events: AuditEvent[] }>('/gateway/audit'),
  refresh: () => mutate<{ requested: true }>('/gateway/refresh', 'POST', {}),
}

