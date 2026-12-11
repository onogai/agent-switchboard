import { tx } from './i18n'
import type { HostOperation } from './adminApi'

// Translate presentation only. Wire IDs and comparisons remain untouched.
const actionNames: Record<string, string> = {
  install: 'Install', update: 'Update', uninstall: 'Uninstall',
  enable: 'Enable runtime', disable: 'Disable runtime',
  start: 'Start', stop: 'Stop', restart: 'Restart',
}
const runtimeNames: Record<string, string> = {
  active: 'Runtime active', passive: 'Runtime passive', activating: 'Runtime activating',
  disabling: 'Runtime disabling', unavailable: 'Runtime unavailable',
}
const processNames: Record<string, string> = {
  running: 'Process running', stopped: 'Process stopped', exited: 'Process exited',
  failed: 'Process failed', transitioning: 'Process transitioning', unknown: 'Process unknown',
}
const requestNames: Record<string, string> = {
  pending: 'Pending approval', approved: 'Approved', rejected: 'Rejected',
  queued: 'Queued', running: 'Executing request', deferred: 'Deferred candidate',
  succeeded: 'Completed', failed: 'Failed', cancelled: 'Cancelled',
}
const phaseNames: Record<string, string> = {
  approval: 'Awaiting approval', queued: 'Queued', claimed: 'Claimed',
  preparing: 'Preparing candidate', prepared: 'Candidate prepared',
  awaiting_activation: 'Awaiting activation', draining: 'Draining calls',
  switching: 'Switching version', reconciling: 'Reconciling contracts',
  verifying_committed: 'Verifying committed deployment', retiring: 'Retiring installation',
  finished: 'Finished',
}
export const hostActionLabel = (value: string) => tx(actionNames[value] || value)
export const hostRuntimeLabel = (value: string) => tx(runtimeNames[value] || value)
export const hostProcessLabel = (value: string) => tx(processNames[value] || value)
export const hostRequestLabel = (value: string) => tx(requestNames[value] || value)
export const hostPhaseLabel = (value: string) => tx(phaseNames[value] || value)
export const hostOperationLabel = (op: HostOperation) =>
  op.status === 'pending' && op.decision_current === false ? tx('Stale request') :
  op.deployment_committed || op.status === 'succeeded'
    ? tx(op.action === 'uninstall' ? 'Uninstalled' : 'Committed')
    : hostRequestLabel(op.status)
