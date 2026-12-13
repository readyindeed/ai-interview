// Execution Inspector calls (M07 D9, A7; REA-93). Read-only GETs; trace
// deletion uses the M03 route (`DELETE /api/debug-traces?session_id=`).
//
// A `null` number is unknown (the provider did not report it): the views show
// "unknown", never 0.

import { ApiError, fetchJson, isObject, sendJson } from '../api/http'
import type { UsageTotals } from '../api/interview'

export interface ToolNode {
  id: string
  llm_call_id: string
  turn_attempt: number
  iteration: number
  sequence: number
  tool_name: string
  phase: string
  status: string
  duration_ms: number | null
  result_meta: Record<string, unknown>
  created_at: string
}

export interface CallNode {
  id: string
  session_id: string | null
  turn_id: string | null
  report_job_id: string | null
  parent_execution_id: string | null
  task: string
  profile: string
  provider: string
  adapter: string
  model_requested: string
  model_reported: string | null
  prompt_id: string
  prompt_version: string
  prompt_sha256: string | null
  attempt: number
  status: string
  error_code: string | null
  input_tokens: number | null
  output_tokens: number | null
  cached_input_tokens: number | null
  reasoning_tokens: number | null
  total_tokens: number | null
  estimated_cost_usd: number | null
  pricing_source: string | null
  ttft_ms: number | null
  latency_ms: number | null
  started_at: string
  finished_at: string
  tool_executions: ToolNode[]
}

export interface TurnNode {
  id: string
  seq: number
  status: string
  attempt_count: number
  phase_at_start: string | null
  error_code: string | null
  workflow_version: string
  created_at: string
  finished_at: string | null
  committed_decision: Record<string, unknown> | null
  calls: CallNode[]
}

export interface PhaseSummaryNode {
  id: string
  phase: string
  prompt_version: string
  llm_call_id: string | null
  created_at: string
}

export interface ReportJobNode {
  id: string
  status: string
  strategy: string
  attempt: number
  provider: string
  quality_model: string
  workflow_version: string
  error_code: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  interrupted_at: string | null
  call_count: number
  attempts: { parent_execution_id: string | null; calls: CallNode[] }[]
}

export interface SessionTree {
  session: {
    id: string
    scenario_id: string
    provider: string
    status: string
    current_phase: string
    created_at: string
  }
  call_count: number
  usage_totals: UsageTotals
  turns: TurnNode[]
  phase_summaries: PhaseSummaryNode[]
  report_jobs: ReportJobNode[]
  other_calls: CallNode[]
}

export interface TraceNode {
  id: string
  created_at: string
  kind: string
  execution_id: string
  payload: Record<string, unknown>
  payload_bytes: number
  truncated: boolean
  redaction_version: string
}

export interface ExecutionDetail {
  call: CallNode
  context_meta: Record<string, unknown> | null
  committed_turn_decision: Record<string, unknown> | null
  traces: TraceNode[]
  traces_note: string | null
}

export interface ReportJobDetail {
  job: ReportJobNode
  usage_totals: UsageTotals
}

/** A light shape check: the listed keys must be there; the server owns the rest. */
function shaped(
  path: string,
  body: unknown,
  keys: readonly string[],
): Record<string, unknown> {
  if (isObject(body) && keys.every((key) => key in body)) return body
  throw new ApiError('invalid_response', `${path} returned an unexpected body`)
}

export async function getSessionExecutions(
  sessionId: string,
): Promise<SessionTree> {
  const path = `/api/inspector/sessions/${encodeURIComponent(sessionId)}/executions`
  const body = shaped(path, await fetchJson(path), [
    'session',
    'call_count',
    'usage_totals',
    'turns',
    'phase_summaries',
    'report_jobs',
    'other_calls',
  ])
  return body as unknown as SessionTree
}

export async function getExecution(
  executionId: string,
): Promise<ExecutionDetail> {
  const path = `/api/inspector/executions/${encodeURIComponent(executionId)}`
  const body = shaped(path, await fetchJson(path), ['call', 'traces'])
  return body as unknown as ExecutionDetail
}

export async function getReportJob(jobId: string): Promise<ReportJobDetail> {
  const path = `/api/inspector/report-jobs/${encodeURIComponent(jobId)}`
  const body = shaped(path, await fetchJson(path), ['job', 'usage_totals'])
  return body as unknown as ReportJobDetail
}

/** `DELETE /api/debug-traces?session_id=` (204): this session's traces only. */
export async function deleteSessionTraces(sessionId: string): Promise<void> {
  const query = new URLSearchParams({ session_id: sessionId })
  await sendJson('DELETE', `/api/debug-traces?${query.toString()}`)
}
