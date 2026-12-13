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

/** A scenario's static lesson (REA-83): read-only Markdown, never AI context. */
export interface LessonDetail {
  id: string
  scenario_id: string
  version: number
  title: string
  markdown: string
}

/**
 * M07 D4 (REA-77): `verified` only after a smoke run; `unverified` when some
 * source says the model can do it; `unknown` without data; `known_incompatible`
 * when the provider says it cannot (such a model is refused).
 */
export type CapabilityStatus =
  'verified' | 'unverified' | 'known_incompatible' | 'unknown'

export type Capability =
  | 'structured_output'
  | 'tool_calling'
  | 'tools_with_structured_output'
  | 'streaming'
  | 'streaming_usage'
  | 'cost_known'
  | 'parallel_tool_calls'

export type ModelProfile = 'fast' | 'balanced' | 'quality'

export interface ProviderStatus {
  provider: Provider
  key_configured: boolean
  /** False in fake mode: a session starts without a key (REA-86). */
  key_required: boolean
  key_source: 'memory' | 'env' | null
  models: { fast: string; balanced: string; quality: string } | null
  /** The worst status among the default model's required capabilities. */
  capability_status: CapabilityStatus | null
}

/** One model from `POST .../models/discover` (M07 D6). */
export interface DiscoveredModel {
  model_id: string
  display_name: string
  max_input_tokens: number | null
  max_output_tokens: number | null
  /** Empty when nothing was checked (fake mode). */
  capabilities: Partial<Record<Capability, CapabilityStatus>>
  eligible: boolean
  warnings: string[]
}

export interface DiscoveryResult {
  provider: Provider
  discovered_at: string
  models: DiscoveredModel[]
  warnings: string[]
}

/** The per-profile models the user picked; a missing profile uses the default. */
export type ModelConfigRequest = Partial<Record<ModelProfile, string>>
export type ModelChoices = Partial<Record<Provider, ModelConfigRequest>>

export interface SessionInfo {
  id: string
  scenario_id: string
  scenario_version: number
  provider: Provider
  status: string
  state_version: number
  created_at: string
  /** M07 D7: what the session runs on unverified or unknown capabilities. */
  capability_warnings?: string[]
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

export async function getLesson(scenarioId: string): Promise<LessonDetail> {
  const path = `/api/scenarios/${encodeURIComponent(scenarioId)}/lesson`
  return object(path, await fetchJson(path)) as unknown as LessonDetail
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

/** Lists the models the key can reach: one outbound call, to this provider only. */
export async function discoverModels(
  provider: Provider,
): Promise<DiscoveryResult> {
  const path = `/api/settings/providers/${provider}/models/discover`
  return object(
    path,
    await sendJson('POST', path),
  ) as unknown as DiscoveryResult
}

/**
 * Starts a session. `modelConfig` is sent only when it names a model: without
 * it the backend uses the provider's default for every profile (M07 D7).
 */
export async function createSession(
  scenarioId: string,
  provider: Provider,
  modelConfig: ModelConfigRequest = {},
): Promise<SessionInfo> {
  const path = '/api/sessions'
  // An empty string is the select's "Default" option: not sent.
  const chosen = Object.fromEntries(
    Object.entries(modelConfig).filter(([, model]) => model !== ''),
  )
  const body = await sendJson('POST', path, {
    scenario_id: scenarioId,
    provider,
    ...(Object.keys(chosen).length > 0 ? { model_config: chosen } : {}),
  })
  return object(path, body) as unknown as SessionInfo
}

export async function getSession(id: string): Promise<SessionDetail> {
  const path = `/api/sessions/${encodeURIComponent(id)}`
  return object(path, await fetchJson(path)) as unknown as SessionDetail
}

// --- Session history (REA-88, M07 A11) --------------------------------------------

/** The newest report job's status (M06 D7); `null` when no report was requested. */
export type ReportJobStatus =
  'pending' | 'running' | 'completed' | 'failed' | 'interrupted'

/** One row of `GET /api/sessions`: these fields only, never messages or keys. */
export interface SessionListItem {
  id: string
  scenario_id: string
  /** From the session's own snapshot; `null` if it has none. */
  scenario_title: string | null
  provider: string
  status: SessionStateView['status']
  current_phase: Phase
  completion_kind: SessionStateView['completion_kind']
  created_at: string
  updated_at: string
  report_status: ReportJobStatus | null
  usage_totals: UsageTotals
}

export interface SessionListPage {
  items: SessionListItem[]
  /** Opaque: only passed back for the next page. `null` on the last page. */
  next_cursor: string | null
}

export const SESSION_PAGE_SIZE = 20

/** One page of the session history, newest first. A UI list only: never AI context. */
export async function listSessions(cursor?: string): Promise<SessionListPage> {
  const query = new URLSearchParams({ limit: String(SESSION_PAGE_SIZE) })
  if (cursor !== undefined) query.set('cursor', cursor)
  const path = `/api/sessions?${query.toString()}`
  const body = object(path, await fetchJson(path))
  if (!Array.isArray(body.items)) {
    throw new ApiError('invalid_response', `${path} did not return items`)
  }
  return body as unknown as SessionListPage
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
