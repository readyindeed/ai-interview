// Report REST calls and the job progress stream (M06 D8, D9; REA-73).
//
// A request and a resume are POSTs: they carry the CSRF header (M00 D7) through
// `sendJson`. Every other call is a read-only GET. The progress stream uses the
// same fetch-based SSE parser as a turn (`SseParser`), with GET and no CSRF
// header: one SSE client style in the app.
//
// Nothing here ever POSTs on its own. A request or a resume can start paid
// provider calls, so only a user's click calls `requestReport` or `resumeJob`.

import {
  ApiError,
  errorFromResponse,
  fetchJson,
  isObject,
  sendJson,
} from '../api/http'
import type { InterviewPhase, UsageTotals } from '../api/interview'
import { type SseMessage, SseParser } from '../api/sse'

// --- the job (D7, D8) ---------------------------------------------------------

export type JobStatus =
  'pending' | 'running' | 'completed' | 'failed' | 'interrupted'

export interface JobProgress {
  total: number
  done: number
  failed: number
}

/** A failed job's code, its fixed message, and whether Resume can help (A8). */
export interface JobErrorData {
  code: string
  message: string
  retryable: boolean
}

export interface ReportJob {
  id: string
  session_id: string
  status: JobStatus
  attempt: number
  progress: JobProgress
  error: JobErrorData | null
  repeat_billing_possible: boolean
}

function jobOf(path: string, body: unknown): ReportJob {
  if (isObject(body) && isObject(body.job) && typeof body.job.id === 'string')
    return body.job as unknown as ReportJob
  throw new ApiError('invalid_response', `${path} returned an unexpected body`)
}

function sessionPath(sessionId: string): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}`
}

/** Starts the session's report job. Only ever called from a user's click. */
export async function requestReport(sessionId: string): Promise<ReportJob> {
  const path = `${sessionPath(sessionId)}/report-jobs`
  return jobOf(path, await sendJson('POST', path, {}))
}

/** Resumes a failed or interrupted job. Only ever called from a user's click. */
export async function resumeJob(jobId: string): Promise<ReportJob> {
  const path = `/api/report-jobs/${encodeURIComponent(jobId)}/resume`
  return jobOf(path, await sendJson('POST', path, {}))
}

/** `null` when one `code` says "not there yet"; any other failure throws. */
async function orNull<T>(load: Promise<T>, code: string): Promise<T | null> {
  try {
    return await load
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status === 404 &&
      error.code === code
    )
      return null
    throw error
  }
}

/** The session's job (A22), or `null` if none was requested. */
export async function getSessionJob(
  sessionId: string,
): Promise<ReportJob | null> {
  const path = `${sessionPath(sessionId)}/report-job`
  return orNull(
    fetchJson(path).then((body) => jobOf(path, body)),
    'report_job_not_found',
  )
}

// --- the report (D8) ------------------------------------------------------------

export type CriterionStatus =
  'scored' | 'not_addressed' | 'insufficient_evidence'

/** A stored message: the only text the report shows as a quotation. */
export interface MessageEvidence {
  kind: 'message'
  alias: string
  message_id: string
  role: string
  content: string
}

export interface CanvasEvidence {
  kind: 'canvas_revision'
  alias: string
  revision_id: string
  revision_no: number
  node_ids: string[] | null
  edge_ids: string[] | null
}

export type Evidence = MessageEvidence | CanvasEvidence

export interface CriterionResult {
  criterion_id: string
  title: string
  phase: InterviewPhase
  status: CriterionStatus
  score: number | null
  weight: number
  /** Model output: shown as the evaluator's words, never as a quotation. */
  rationale: string
  evidence: Evidence[]
}

export interface SynthesisItem {
  text: string
  criterion_ids: string[]
  evidence: Evidence[]
}

/** Decimals arrive as strings (`"55.56"`), so no digit is lost. */
export interface PhaseScore {
  score: string | null
  reason: 'insufficient_evidence' | 'no_criteria' | null
  evaluated_weight_ratio: string | null
}

export interface PhaseExit {
  from_phase: InterviewPhase
  to_phase: string
  exit_reason:
    'coverage_met' | 'candidate_request' | 'turn_limit' | 'early_finish'
  unmet_item_ids: string[]
  /** The phase's active time, paused time excluded; `null` if not recorded (REA-144). */
  active_ms: number | null
}

export type CoverageStatus = 'not_met' | 'partial' | 'met'

export interface Report {
  id: string
  job_id: string
  session_id: string
  overall_score: string | null
  overall_reason: string | null
  evaluated_weight_ratio: string
  phase_scores: Partial<Record<InterviewPhase, PhaseScore>>
  criteria: CriterionResult[]
  synthesis: {
    strengths: SynthesisItem[]
    weaknesses: SynthesisItem[]
    recommendations: SynthesisItem[]
  }
  coverage: {
    coverage: Partial<Record<InterviewPhase, Record<string, CoverageStatus>>>
    phase_transitions: PhaseExit[]
    checklist_labels: Record<string, string>
  }
  versions: {
    rubric_version: number
    prompt_versions: Record<string, string>
    workflow_version: string
    provider: string
    quality_model: string
    app_version: string
  }
  usage_totals: UsageTotals
  created_at: string
}

/** The session's report, or `null` while it does not exist. */
export async function getReport(sessionId: string): Promise<Report | null> {
  const path = `${sessionPath(sessionId)}/report`
  return orNull(
    fetchJson(path).then((body) => {
      if (isObject(body) && isObject(body.report))
        return body.report as unknown as Report
      throw new ApiError(
        'invalid_response',
        `${path} returned an unexpected body`,
      )
    }),
    'report_not_found',
  )
}

// --- history (SQL only, never fed to a model) -----------------------------------

export interface ReportListItem {
  report_id: string
  session_id: string
  scenario_id: string
  created_at: string
  overall_score: string | null
}

export async function listReports(
  scenarioId: string,
): Promise<ReportListItem[]> {
  const path = `/api/reports?scenario_id=${encodeURIComponent(scenarioId)}`
  const body = await fetchJson(path)
  if (!Array.isArray(body))
    throw new ApiError(
      'invalid_response',
      `${path} returned an unexpected body`,
    )
  return body as ReportListItem[]
}

// --- the progress stream (D9) ---------------------------------------------------

interface Envelope<T extends string, D> {
  type: T
  seq: number
  job_id: string
  data: D
}

export interface JobStatusData {
  status: JobStatus
  progress: JobProgress
  attempt: number
  error: JobErrorData | null
  repeat_billing_possible: boolean
}

// job.status → job.progress* → (job.completed | job.failed)?
// An interrupted job's stream ends right after its snapshot.
export type JobEvent =
  | Envelope<'job.status', JobStatusData>
  | Envelope<
      'job.progress',
      { criterion_id: string; done: number; failed: number; total: number }
    >
  | Envelope<'job.completed', { report_id: string }>
  | Envelope<'job.failed', JobErrorData>

const KNOWN_TYPES = new Set<string>([
  'job.status',
  'job.progress',
  'job.completed',
  'job.failed',
])

/** The typed event in one message, or `null` for a type this client does not know. */
export function parseJobEvent(message: SseMessage): JobEvent | null {
  if (!KNOWN_TYPES.has(message.event)) return null
  let body: unknown
  try {
    body = JSON.parse(message.data)
  } catch {
    throw new ApiError('invalid_response', 'a job event was not JSON')
  }
  if (
    !isObject(body) ||
    body.type !== message.event ||
    typeof body.seq !== 'number' ||
    typeof body.job_id !== 'string' ||
    !isObject(body.data)
  ) {
    throw new ApiError('invalid_response', 'a job event had an unknown shape')
  }
  return body as unknown as JobEvent
}

export type JobStreamOutcome =
  /** The server closed the stream: after a terminal event or an interrupted snapshot. */
  | { kind: 'ended' }
  /** The caller aborted it (the view went away). */
  | { kind: 'aborted' }
  /** The connection broke. The job is not affected; a new stream gives a fresh snapshot. */
  | { kind: 'disconnected' }

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

/**
 * GET the job's progress stream and call `onEvent` for every event, in order.
 * Closing it never affects the job (D9).
 */
export async function streamJobEvents(
  jobId: string,
  {
    signal,
    onEvent,
  }: { signal: AbortSignal; onEvent: (event: JobEvent) => void },
): Promise<JobStreamOutcome> {
  const path = `/api/report-jobs/${encodeURIComponent(jobId)}/events`
  let response: Response
  try {
    response = await fetch(path, {
      method: 'GET',
      // Read-only: no X-App-Request header (M00 D7 checks unsafe methods only).
      headers: { Accept: 'text/event-stream' },
      signal,
    })
  } catch (error) {
    if (isAbort(error) || signal.aborted) return { kind: 'aborted' }
    throw new ApiError('network', `${path} could not be reached`)
  }
  if (!response.ok) throw await errorFromResponse(path, response)
  if (response.body === null) return { kind: 'disconnected' }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const parser = new SseParser()
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) return { kind: 'ended' }
      for (const message of parser.feed(
        decoder.decode(value, { stream: true }),
      )) {
        const event = parseJobEvent(message)
        if (event !== null) onEvent(event)
      }
    }
  } catch (error) {
    if (isAbort(error) || signal.aborted) return { kind: 'aborted' }
    if (error instanceof ApiError) throw error
    return { kind: 'disconnected' }
  } finally {
    reader.cancel().catch(() => undefined)
  }
}
