import type { HostInstallation, HostLifecycleRequest, HostOperation, HostRecipe, HostRuntimeStatus } from './adminApi'

export const validHostId = (id: string) => /^[a-z][a-z0-9]{0,31}$/.test(id)
export const recipeText = (recipe: HostRecipe | null | undefined, field: string) =>
  typeof recipe?.[field] === 'string' ? String(recipe[field]) : ''
export const recipeName = (recipe: HostRecipe | null | undefined, id: string) => recipeText(recipe, 'display_name') || id
export const isOpenOperation = (op: HostOperation) => ['pending', 'approved', 'running', 'deferred'].includes(op.status) && !(op.status === 'pending' && op.decision_current === false)
export const visibleInstallation = (row: HostInstallation) => !!(row.installation.installed || row.installation.deferred_operation || row.deployment?.committed_version)
export const isPendingLifecycle = (r: HostLifecycleRequest) => r.status === 'queued' || r.status === 'running'
export const pendingOperation = (operations: HostOperation[], id: string) =>
  operations.find(op => op.target === id && isOpenOperation(op) && op.status !== 'pending') || operations.find(op => op.target === id && isOpenOperation(op))
export const pendingLifecycle = (runtime: HostRuntimeStatus | undefined, target: string | null) =>
  runtime?.requests.find(r => r.target === target && isPendingLifecycle(r))
export const confirmedStopped = (runtime: HostRuntimeStatus | undefined) =>
  runtime?.physical?.observed === 'stopped' && runtime.physical.desired_running === false
export const runtimeAccepting = (runtime: HostRuntimeStatus | undefined) =>
  !!runtime?.activation_requested && runtime.observed.reachable && runtime.observed.phase === 'active' &&
  runtime.physical_execution_permitted !== false && !pendingLifecycle(runtime, null)

type Status = { label: string; color: 'success' | 'default' | 'warning' | 'error' | 'info'; reason?: string }
export function installationStatus(row: HostInstallation, runtime: HostRuntimeStatus | undefined, operations: HostOperation[]): Status {
  const { installation: i, deployment: d } = row
  const op = pendingOperation(operations, i.id)
  const transition = pendingLifecycle(runtime, i.id) || pendingLifecycle(runtime, null)
  if (transition) return { label: transition.action === 'stop' || transition.action === 'disable' ? 'Stopping' : 'Starting', color: 'info' }
  if (op && (op.status === 'approved' || op.status === 'running')) {
    return { label: op.action === 'install' ? 'Installing' : op.action === 'update' ? 'Updating' : 'Removing', color: 'info' }
  }
  if (op?.status === 'pending') return { label: 'Pending approval', color: 'warning' }
  if (i.deferred_operation || op?.status === 'deferred') return { label: 'Waiting for activation', color: 'warning', reason: i.enabled ? 'Deployment is staged, not ready.' : 'Start this MCP to activate the staged deployment.' }
  if (!runtime || !runtime.observed.reachable) return confirmedStopped(runtime)
    ? { label: 'Stopped', color: 'default', reason: 'Host container is stopped.' }
    : { label: 'Unavailable', color: 'error', reason: 'Host runtime is unreachable.' }
  if (runtime.observed.phase === 'activating' || runtime.observed.phase === 'disabling') return { label: runtime.observed.phase === 'activating' ? 'Starting' : 'Stopping', color: 'info' }
  const process = runtime.observed.processes.find(p => p.id === i.id)?.status
  if (process === 'transitioning') return { label: i.enabled ? 'Starting' : 'Stopping', color: 'info' }
  if (runtime.physical_execution_permitted === false) return { label: 'Unavailable', color: 'warning', reason: 'Physical Host execution is not permitted.' }
  if (!runtime.activation_requested || runtime.observed.phase === 'passive') return { label: 'Stopped', color: 'default', reason: 'Runtime is passive.' }
  if (runtime.observed.phase !== 'active') return { label: 'Unavailable', color: 'warning', reason: 'Host runtime is not active.' }
  if (!i.enabled) return { label: 'Stopped', color: 'default', reason: 'Individual activation is disabled.' }
  if (row.source_enabled === false) return { label: 'Disabled', color: 'default', reason: 'Registry source is disabled.' }
  if (process === 'failed' || process === 'exited') return { label: 'Failed', color: 'error', reason: 'MCP process failed or exited.' }
  if (!i.installed || !d?.committed_version || d.gate_closed !== 0) return { label: 'Unavailable', color: 'warning', reason: 'Deployment gate is closed or no version is committed.' }
  if (process !== 'running') return { label: 'Unavailable', color: 'warning', reason: 'MCP process is not running.' }
  if (row.source_enabled !== true || row.source_status !== 'online' || !row.last_discovery) return { label: 'Unavailable', color: 'warning', reason: row.source_error || 'Registry has not verified the MCP catalog.' }
  return { label: 'Ready', color: 'success' }
}

export function installationActions(row: HostInstallation, runtime: HostRuntimeStatus | undefined, operations: HostOperation[]) {
  const i = row.installation
  const op = pendingOperation(operations, i.id)
  const busy = !!pendingLifecycle(runtime, i.id) || !!pendingLifecycle(runtime, null) || (op?.status === 'approved' || op?.status === 'running')
  const known = !!runtime && (runtime.observed.reachable || confirmedStopped(runtime))
  const canActivate = runtimeAccepting(runtime)
  const canChangeIntent = known && !busy
  const process = runtime?.observed.processes.find(p => p.id === i.id)?.status
  const recovering = !!i.deferred_operation || row.deployment?.gate_closed === 1 || process !== 'running' || row.source_status !== 'online'
  return {
    start: canChangeIntent && (!i.enabled || (canActivate && recovering)) && !!(i.installed || i.deferred_operation),
    stop: canChangeIntent && !!i.enabled && !!(i.installed || i.deferred_operation),
    restart: !busy && canActivate && !!i.installed && !!i.enabled && !i.deferred_operation && process === 'running',
    update: !busy && canActivate && !!i.installed && !op && !i.deferred_operation,
    uninstall: !busy && !!i.installed && !op && !i.deferred_operation,
  }
}
