import type { BulkRequest, GatewayTool } from './adminApi'

/** A quick approval keeps existing grants and adopts upstream only when explicitly selected. */
export function quickApprovalRequest(tool: GatewayTool, extraProfiles: readonly string[], knownProfiles: readonly string[], adoptObserved = false): BulkRequest {
  const allowed = new Set<string>(knownProfiles)
  const extra = [...new Set(extraProfiles)].filter(profile =>
    allowed.has(profile) && !tool.grants.includes(profile))
  return {
    ids: [tool.id],
    operation: extra.length ? 'approve_assign' : 'approve',
    profiles: extra,
    adopt_observed: adoptObserved && !tool.parent_id,
  }
}

export function quickApprovalWillExposeTool(tool: GatewayTool, extraProfiles: readonly string[], knownProfiles: readonly string[]): boolean {
  // Health is diagnostic; approval + grants govern access, not last-seen
  // source connectivity. Contract eligibility is checked server-side.
  return tool.source_enabled &&
    (tool.grants.some(profile => knownProfiles.includes(profile)) || quickApprovalRequest(tool, extraProfiles, knownProfiles).profiles.length > 0)
}

export function initialApprovalProfiles(profile: string | null, enabledProfiles: readonly string[]): string[] {
  return profile && enabledProfiles.includes(profile) ? [profile] : []
}
