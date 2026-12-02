// Typed calls for scenarios, provider keys and sessions (M01 D7).
//
// Each function checks only what the UI relies on to not crash (the body is an
// object or a list); the backend validates every response with Pydantic. Paths
// are fixed strings built from ids the backend gave us, encoded anyway.

import { ApiError, fetchJson, isObject, sendJson } from './http'

export type Provider = 'openai' | 'baseten'
export const PROVIDERS: readonly Provider[] = ['openai', 'baseten']

export interface ScenarioSummary {
  id: string
  title: string
  version: number
  summary: string
}

export interface ScenarioDetail {
  id: string
  title: string
  version: number
  problem_markdown: string
}

export interface ProviderStatus {
  provider: Provider
  key_configured: boolean
  /** False in fake mode: a session starts without a key (REA-86). */
  key_required: boolean
  key_source: 'memory' | 'env' | null
  models: { fast: string; balanced: string; quality: string } | null
  capability_status: 'verified' | 'unverified' | null
}

export interface SessionInfo {
  id: string
  scenario_id: string
  scenario_version: number
  provider: Provider
  status: string
  state_version: number
  created_at: string
}

export interface Message {
  id: string
  turn_id: string
  role: 'candidate' | 'assistant'
  content: string
  created_at: string
}

export interface TurnInfo {
  id: string
  seq: number
  client_turn_id: string
  status: 'running' | 'completed' | 'failed' | 'cancelled'
  attempt_count: number
  error_code: string | null
}

/** One provider call. `null` means unknown, never zero (D13). */
export interface CallUsage {
  llm_call_id: string
  input_tokens: number | null
  output_tokens: number | null
  cached_input_tokens: number | null
  reasoning_tokens: number | null
  estimated_cost_usd: number | null
  ttft_ms: number | null
  latency_ms: number | null
}

/** Sums of the known values; `incomplete` when any value was unknown (D13). */
export interface UsageTotals {
  input_tokens: number
  output_tokens: number
  cached_input_tokens: number
  estimated_cost_usd: number
  incomplete: boolean
}

export interface SessionDetail {
  session: SessionInfo
  messages: Message[]
  turns: TurnInfo[]
  usage_totals: UsageTotals
}

// --- Interview phases and lifecycle (M02 D1, D2, D12) ---------------------------

/** The six interview phases, in their fixed order, then `completed` (D1). */
export type InterviewPhase =
  | 'problem_introduction'
  | 'requirements_clarification'
  | 'capacity_estimation'
  | 'high_level_design'
  | 'deep_dive'
  | 'tradeoffs_wrapup'

export type Phase = InterviewPhase | 'completed'

export type ExitReason =
  'coverage_met' | 'candidate_request' | 'turn_limit' | 'early_finish'

export interface PhaseView {
  id: InterviewPhase
  state: 'pending' | 'current' | 'done'
  /** Why the phase ended; `null` while it has not ended. */
  exit_reason: ExitReason | null
}

/**
 * The committed state of a session (D12). The page shows only this: it never
 * moves the stepper itself, so what it shows is always what the server stored.
 */
export interface SessionStateView {
  status: 'active' | 'paused' | 'completed'
  completion_kind: 'full' | 'early_finish' | null
  current_phase: Phase
  phases: PhaseView[]
  phase_turn_count: number
  phase_turn_limit: number | null
  soft_target_s: number | null
  active_elapsed_s: number
  over_soft_target: boolean
  /** Sent back with the next pause, resume or finish (D7). */
  state_version: number
}

// The first status call imports LiteLLM on the backend to check model
// capabilities, which can take a few seconds on a cold start.
const PROVIDERS_TIMEOUT_MS = 20_000

function list(path: string, body: unknown): unknown[] {
  if (!Array.isArray(body)) {
    throw new ApiError('invalid_response', `${path} did not return a list`)
  }
  return body
}

function object(path: string, body: unknown): Record<string, unknown> {
  if (!isObject(body)) {
    throw new ApiError('invalid_response', `${path} did not return an object`)
  }
  return body
}

export async function getScenarios(): Promise<ScenarioSummary[]> {
  const path = '/api/scenarios'
  return list(path, await fetchJson(path)) as ScenarioSummary[]
}

export async function getScenario(id: string): Promise<ScenarioDetail> {
  const path = `/api/scenarios/${encodeURIComponent(id)}`
  return object(path, await fetchJson(path)) as unknown as ScenarioDetail
}

export async function getProviders(): Promise<ProviderStatus[]> {
  const path = '/api/settings/providers'
  const body = await fetchJson(path, PROVIDERS_TIMEOUT_MS)
  return list(path, body) as ProviderStatus[]
}

/**
 * Stores a key in backend memory only (never in the browser). The key is in
 * this request's body and nowhere else: callers must not keep it in state.
 */
export async function putProviderKey(
  provider: Provider,
  apiKey: string,
): Promise<void> {
  await sendJson('PUT', `/api/settings/providers/${provider}/key`, {
    api_key: apiKey,
  })
}

export async function deleteProviderKey(provider: Provider): Promise<void> {
  await sendJson('DELETE', `/api/settings/providers/${provider}/key`)
}

export async function createSession(
  scenarioId: string,
  provider: Provider,
): Promise<SessionInfo> {
  const path = '/api/sessions'
  const body = await sendJson('POST', path, {
    scenario_id: scenarioId,
    provider,
  })
  return object(path, body) as unknown as SessionInfo
}

export async function getSession(id: string): Promise<SessionDetail> {
  const path = `/api/sessions/${encodeURIComponent(id)}`
  return object(path, await fetchJson(path)) as unknown as SessionDetail
}

export async function getSessionState(id: string): Promise<SessionStateView> {
  const path = `/api/sessions/${encodeURIComponent(id)}/state`
  return object(path, await fetchJson(path)) as unknown as SessionStateView
}

async function lifecycle(
  id: string,
  action: 'pause' | 'resume' | 'finish',
  body: Record<string, unknown>,
): Promise<SessionStateView> {
  const path = `/api/sessions/${encodeURIComponent(id)}/${action}`
  const answer = await sendJson('POST', path, body)
  return object(path, answer) as unknown as SessionStateView
}

/**
 * Pause, resume and finish send the `state_version` the page last saw. If the
 * session changed in the meantime the backend answers 409 `state_conflict`
 * (D7), and the page reloads the state instead of guessing.
 */
export function pauseSession(
  id: string,
  expectedStateVersion: number,
): Promise<SessionStateView> {
  return lifecycle(id, 'pause', {
    expected_state_version: expectedStateVersion,
  })
}

export function resumeSession(
  id: string,
  expectedStateVersion: number,
): Promise<SessionStateView> {
  return lifecycle(id, 'resume', {
    expected_state_version: expectedStateVersion,
  })
}

/** Early finish. `confirm: true` is required: the user confirmed it (D12). */
export function finishSession(
  id: string,
  expectedStateVersion: number,
): Promise<SessionStateView> {
  return lifecycle(id, 'finish', {
    expected_state_version: expectedStateVersion,
    confirm: true,
  })
}

export function turnPath(sessionId: string): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/turns`
}

export function retryPath(sessionId: string, turnId: string): string {
  return `${turnPath(sessionId)}/${encodeURIComponent(turnId)}/retry`
}
