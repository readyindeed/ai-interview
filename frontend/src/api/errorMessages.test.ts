import { describe, expect, it } from 'vitest'
import type { UserAction } from './sse'
import {
  ERROR_MESSAGES,
  type KnownErrorCode,
  actionHint,
  errorMessage,
} from './errorMessages'

// Every code the chat can show (REA-88): the gateway and turn codes of the
// error event (M01 D10, M02, M03, M05), the refusals of the turn and lifecycle
// routes (M01 D7, M02 D12, M04 D10, M07 A2) and the page's own two codes.
// Written out here on purpose: a code that is added to the mapping or removed
// from it must change this list too.
const CODES: readonly KnownErrorCode[] = [
  'provider_key_missing',
  'provider_auth_failed',
  'provider_permission_denied',
  'provider_quota_exhausted',
  'model_not_found',
  'context_too_large',
  'content_policy',
  'provider_bad_request',
  'provider_rate_limited',
  'provider_unavailable',
  'provider_timeout',
  'stream_interrupted',
  'internal_error',
  'decision_invalid',
  'model_capability_missing',
  'decision_truncated',
  'decision_refused',
  'response_truncated',
  'context_budget_exceeded',
  'context_window_unknown',
  'phase_summary_failed',
  'phase_summary_invalid',
  'agent_loop_aborted',
  'tool_context_exceeded',
  'state_conflict',
  'validation_error',
  'model_not_configured',
  'session_not_found',
  'session_outdated',
  'idempotency_conflict',
  'turn_in_progress',
  'turn_already_completed',
  'turn_retry_required',
  'turn_not_retryable',
  'turn_not_running',
  'session_paused',
  'session_completed',
  'canvas_out_of_sync',
  'connection_lost',
  'canvas_not_saved',
]

describe('errorMessage', () => {
  it('has exactly one message for every listed code', () => {
    expect(Object.keys(ERROR_MESSAGES).sort()).toEqual([...CODES].sort())
    for (const code of CODES) {
      const message = errorMessage(code)
      expect(message, code).toBe(ERROR_MESSAGES[code])
      expect(message.length, code).toBeGreaterThan(10)
      // A known code never falls back to the generic text.
      expect(message, code).not.toContain('Request ID')
    }
  })

  // The issue's decisions (REA-88): what each kind of error tells the user to do.
  it.each<[KnownErrorCode, RegExp]>([
    ['provider_key_missing', /open the provider settings/i],
    ['provider_auth_failed', /open the provider settings/i],
    ['provider_rate_limited', /wait a moment, then retry/i],
    ['provider_unavailable', /retry the turn/i],
    ['provider_timeout', /retry the turn/i],
    ['stream_interrupted', /The answer was interrupted\. Retry the turn\./],
    ['decision_invalid', /decision could not be read/],
    ['model_capability_missing', /new session with another model/i],
    ['session_paused', /resume/i],
    [
      'context_budget_exceeded',
      /finish the interview early or start a new session/i,
    ],
    ['session_completed', /has ended/i],
  ])('%s says what to do next', (code, expected) => {
    expect(errorMessage(code)).toMatch(expected)
  })

  it('falls back to a generic message with the code and the request ID', () => {
    expect(errorMessage('csrf_rejected', 'a1b2c3')).toBe(
      'Something went wrong (csrf_rejected). Reload the page and try again. ' +
        'If it happens again, report request ID a1b2c3.',
    )
  })

  it('leaves the request ID out of the fallback when there is none', () => {
    expect(errorMessage('brand_new_code')).toBe(
      'Something went wrong (brand_new_code). Reload the page and try again.',
    )
  })

  it('never treats an inherited object key as a known code', () => {
    expect(errorMessage('toString')).toContain('Something went wrong')
    expect(errorMessage('__proto__')).toContain('Something went wrong')
  })
})

// The metadata each code arrives with, as the backend sends it: the error
// event's (`ERROR_TABLE` in llm/errors.py, `TURN_ERROR_TABLE` in
// interview/events.py) and ChatView's for refusals and its own codes. Copied
// here so the copy can be checked against it.
const META: Record<KnownErrorCode, [retryable: boolean, action: UserAction]> = {
  provider_key_missing: [false, 'configure_key'],
  provider_auth_failed: [false, 'configure_key'],
  provider_permission_denied: [false, 'check_provider_account'],
  provider_quota_exhausted: [false, 'check_provider_account'],
  model_not_found: [false, 'none'],
  context_too_large: [false, 'edit_input'],
  content_policy: [false, 'edit_input'],
  provider_bad_request: [false, 'none'],
  provider_rate_limited: [true, 'wait_and_retry'],
  provider_unavailable: [true, 'retry'],
  provider_timeout: [true, 'retry'],
  stream_interrupted: [true, 'retry'],
  internal_error: [true, 'retry'],
  decision_invalid: [true, 'retry'],
  model_capability_missing: [false, 'none'],
  decision_truncated: [true, 'retry'],
  decision_refused: [false, 'edit_input'],
  response_truncated: [true, 'retry'],
  context_budget_exceeded: [false, 'none'],
  context_window_unknown: [false, 'none'],
  phase_summary_failed: [true, 'retry'],
  phase_summary_invalid: [true, 'retry'],
  agent_loop_aborted: [true, 'retry'],
  tool_context_exceeded: [true, 'retry'],
  state_conflict: [true, 'retry'],
  // Refusals before the stream: never retryable, except turn_retry_required.
  validation_error: [false, 'none'],
  model_not_configured: [false, 'none'],
  session_not_found: [false, 'none'],
  session_outdated: [false, 'none'],
  idempotency_conflict: [false, 'none'],
  turn_in_progress: [false, 'none'],
  turn_already_completed: [false, 'none'],
  turn_retry_required: [true, 'retry'],
  turn_not_retryable: [false, 'none'],
  turn_not_running: [false, 'none'],
  session_paused: [false, 'none'],
  session_completed: [false, 'none'],
  canvas_out_of_sync: [false, 'none'],
  connection_lost: [true, 'retry'],
  canvas_not_saved: [false, 'none'],
}

describe('the copy agrees with retryable and user_action', () => {
  it.each(CODES)('%s', (code) => {
    const [retryable, action] = META[code]
    const text = `${errorMessage(code)} ${actionHint(action) ?? ''}`
    // "Retry" is offered exactly when the Retry button is (retryable).
    if (retryable) expect(text).toMatch(/\bretry\b/i)
    else expect(text).not.toMatch(/\bretry\b/i)
    if (action === 'configure_key')
      expect(text).toMatch(/open the provider settings/i)
    if (action === 'check_provider_account')
      expect(text).toMatch(/provider account/i)
    if (action === 'edit_input') expect(text).toMatch(/edit your message/i)
    if (action === 'wait_and_retry') expect(text).toMatch(/wait a moment/i)
  })
})

describe('actionHint', () => {
  it('adds a hint only where the message does not already say it', () => {
    expect(actionHint('check_provider_account')).toBe(
      'Check your provider account, then send your message again.',
    )
    expect(actionHint('edit_input')).toBe(
      'Edit your message and send it again.',
    )
    expect(actionHint('wait_and_retry')).toBe('Wait a moment before you retry.')
    expect(actionHint('configure_key')).toBeNull()
    expect(actionHint('retry')).toBeNull()
    expect(actionHint('none')).toBeNull()
  })
})
