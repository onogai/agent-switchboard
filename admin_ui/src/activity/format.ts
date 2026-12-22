import { languageTag, tx } from '../i18n'
import type { ObservedMetrics } from './contracts'
export const number = (value: number) => value.toLocaleString(languageTag(), { maximumFractionDigits: 1 })
export const rate = (value: number | null) => value === null ? '—' : value > 0 && value < 0.001 ? '<0.1%' : (value * 100).toLocaleString(languageTag(), { maximumFractionDigits: 1 }) + '%'
export const bytes = (value: number | null) => value === null ? '—' : value < 1024 ? number(value) + ' B' :
  value < 1048576 ? number(value / 1024) + ' KiB' : number(value / 1048576) + ' MiB'
export const duration = (value: number | null) => value === null ? '—' : value < 1000 ? number(value) + ' ms' : number(value / 1000) + ' s'
export const time = (value: string) => new Date(value).toLocaleString(languageTag(), { year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', timeZoneName:'shortOffset' })
export const bucketTime = (value: string) => new Date(value).toLocaleString(languageTag(), { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'shortOffset' })
export const responseCoverage = (m: ObservedMetrics) => m.observed_calls > 0 && m.known_response_calls < m.observed_calls ? `${number(m.known_response_calls)}/${number(m.observed_calls)} ${tx('measured')}` : ''
const errorLabels: Record<string, string> = { denied: 'Access denied', validation: 'Validation error', timeout: 'Timeout', upstream_error: 'Upstream error', transport_error: 'Transport error', internal_error: 'Internal error', unknown: 'Unknown error category' }
export const errorLabel = (kind: string) => tx(errorLabels[kind] || errorLabels.unknown)
export const statusLabel = (status: string) => tx(status === 'success' ? 'Success' : status === 'cancelled' ? 'Cancelled' : status === 'error' ? 'Error' : 'Unknown')
