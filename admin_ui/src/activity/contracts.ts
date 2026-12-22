import type { Scope, AnalyticsSelection, ExecutionsSelection, CallSelection, Direction } from './model'
export type ObservedMetrics = {
  observed_calls: number; success_calls: number; error_calls: number; cancelled_calls: number; unknown_outcome_calls: number;
  error_rate: number | null; avg_duration_ms: number | null; known_response_calls: number;
  avg_response_bytes: number | null; total_response_bytes: number | null;
}
export type ActivityPageResult<T> = {
  rows: T[]; total: number; offset: number; limit: number; next_offset: number | null; offset_capped: boolean;
  bounds: { start: string; end: string }; filters: { source_id: string[]; tool_id: string[]; profile: string[] };
  truncated_filters: string[]; source_labels: Record<string, string>; profile_labels: Record<string, string>; tool_labels: Record<string, string>;
}
export type AnalyticsRow = ObservedMetrics & { group_id: string; source_id: string; p95_duration_ms: number | null }
export type TimeBucket = { bucket: number; start: string; end: string; partial: boolean; observed_calls: number; success_calls: number; error_calls: number; cancelled_calls: number; unknown_outcome_calls: number }
export type AnalyticsResult = ActivityPageResult<AnalyticsRow> & { summary: ObservedMetrics; error_breakdown: Record<string, number>; series: TimeBucket[] }
export type ExecutionRow = ObservedMetrics & { correlation_id: string; first_started_at: string; last_started_at: string; distinct_mcps: number }
export type ExecutionsResult = ActivityPageResult<ExecutionRow> & { coverage: { observed_calls: number; tagged_observed_calls: number } }
export type CallRow = { id: number; started_at: string; source_id: string; tool_id: string; profile: string; duration_ms: number;
  status: string; error_kind: string | null; request_bytes: number | null; response_bytes: number | null; correlation_id: string | null }
export type CallsResult = ActivityPageResult<CallRow> & { summary: ObservedMetrics; error_breakdown: Record<string, number>; correlation_sources?: string[]; correlation_sources_truncated?: boolean }
export type AnalyticsRequest = Scope & AnalyticsSelection & { limit: number }
export type ExecutionsRequest = Scope & Pick<ExecutionsSelection, 'sort' | 'direction' | 'offset'> & { limit: number }
export type CallsRequest = Scope & CallSelection & { limit: number; direction: Direction }
