// What the chat says about an error (REA-88, M07 A11): one message per error
// code, in this one mapping.
//
// The backend sends a `message` with each error too. The page shows the text
// below instead, so every error reads the same wherever it comes from (the
// turn's `error` event, a JSON refusal before the stream, or the page itself)
// and says what to do next. The buttons (Retry, Open provider settings,
// Resume) come from `user_action`, the turn state and the session controls,
// not from this text.
//
// `Record<KnownErrorCode, string>` makes TypeScript refuse a code without a
// message. An unknown code (a newer backend, a CSRF refusal) gets the generic
// fallback with the request ID, so a user can report it.
//
// The copy follows each code's `retryable` and `user_action`: it says "retry"
// exactly when the Retry button is offered (errorMessages.test.ts checks it).

import type { UserAction } from './sse'

export type KnownErrorCode =
  // The turn's `error` event (M01 D10, M02 D9, REA-122, M03 D14, M05).
  | 'provider_key_missing'
  | 'provider_auth_failed'
  | 'provider_permission_denied'
  | 'provider_quota_exhausted'
  | 'model_not_found'
  | 'context_too_large'
  | 'content_policy'
  | 'provider_bad_request'
  | 'provider_rate_limited'
  | 'provider_unavailable'
  | 'provider_timeout'
  | 'stream_interrupted'
  | 'internal_error'
  | 'decision_invalid'
  | 'model_capability_missing'
  | 'decision_truncated'
  | 'decision_refused'
  | 'response_truncated'
  | 'context_budget_exceeded'
  | 'context_window_unknown'
  | 'phase_summary_failed'
  | 'phase_summary_invalid'
  | 'agent_loop_aborted'
  | 'tool_context_exceeded'
  | 'state_conflict'
  // Refusals of the turn and lifecycle routes (M01 D7, M02 D12, M04 D10).
  | 'validation_error'
  | 'model_not_configured'
  | 'session_not_found'
  | 'session_outdated'
  | 'idempotency_conflict'
  | 'turn_in_progress'
  | 'turn_already_completed'
  | 'turn_retry_required'
  | 'turn_not_retryable'
  | 'turn_not_running'
  | 'session_paused'
  | 'session_completed'
  | 'canvas_out_of_sync'
  // The page's own: no answer at all, or the canvas flush before a turn failed.
  | 'connection_lost'
  | 'canvas_not_saved'

const OPEN_SETTINGS = 'Open the provider settings and enter a valid API key.'
const NEW_SESSION_OTHER_MODEL = 'Start a new session with another model.'

export const ERROR_MESSAGES: Readonly<Record<KnownErrorCode, string>> = {
  provider_key_missing: `No API key is configured for this provider. ${OPEN_SETTINGS}`,
  provider_auth_failed: `The provider rejected the API key. ${OPEN_SETTINGS}`,
  provider_permission_denied: 'The API key is not allowed to use this model.',
  provider_quota_exhausted: 'The provider account has no quota left.',
  model_not_found: `The provider does not know this session's model. ${NEW_SESSION_OTHER_MODEL}`,
  context_too_large: 'The conversation is too long for this model.',
  content_policy: 'The provider refused this content.',
  provider_bad_request: 'The provider rejected the request.',
  provider_rate_limited:
    'The provider is rate limiting requests. Wait a moment, then retry.',
  provider_unavailable: 'The provider could not be reached. Retry the turn.',
  provider_timeout: 'The provider did not answer in time. Retry the turn.',
  stream_interrupted: 'The answer was interrupted. Retry the turn.',
  internal_error: 'Something went wrong on our side. Retry the turn.',
  decision_invalid:
    "The interviewer's decision could not be read. Retry the turn.",
  model_capability_missing:
    "This session's model cannot do what the interviewer needs in this phase " +
    `(structured decisions or tool calls). ${NEW_SESSION_OTHER_MODEL}`,
  decision_truncated:
    "The interviewer's decision was cut off at the output limit. Retry the turn.",
  decision_refused:
    'The interviewer model declined to respond to this message.',
  response_truncated:
    'The answer was cut off at the output limit. Retry the turn.',
  // `none`, not `edit_input` (M03 A16): no edit of the message shrinks it.
  context_budget_exceeded:
    'The interview context has grown too large for this model. Finish the ' +
    'interview early or start a new session with a model that has a larger ' +
    'context.',
  context_window_unknown:
    'The context size of this model is unknown. Set ' +
    `APP_<PROVIDER>_MAX_INPUT_TOKENS for it, or ${NEW_SESSION_OTHER_MODEL.toLowerCase()}`,
  phase_summary_failed:
    'The summary of the previous phase could not be made. Retry the turn.',
  phase_summary_invalid:
    'The summary of the previous phase could not be read. Retry the turn.',
  agent_loop_aborted:
    "The interviewer's decision did not finish. Retry the turn.",
  tool_context_exceeded:
    "The interviewer's tool results did not fit this model's context. Retry " +
    'the turn; if it happens again, finish the interview or start a new ' +
    'session with a model that has a larger context.',
  state_conflict: 'The session changed while this turn ran. Retry the turn.',
  validation_error:
    'The message could not be sent as it is. Check it and send it again.',
  model_not_configured:
    'No model is configured for this provider. Open the provider settings.',
  session_not_found: 'This session no longer exists. Start a new interview.',
  session_outdated:
    'This session was created by an older version and cannot continue. ' +
    'Start a new session.',
  idempotency_conflict:
    'This turn was already sent with different text. Reload the page.',
  turn_in_progress:
    'A turn is already running in this session. Wait until it finishes.',
  turn_already_completed: 'This turn is already completed.',
  turn_retry_required: 'This turn failed or was cancelled. Retry it.',
  turn_not_retryable:
    'Only the latest failed or cancelled turn can be retried. Reload the page.',
  turn_not_running: 'This turn is no longer running.',
  session_paused: 'The interview is paused. Resume it to continue.',
  session_completed: 'This interview has ended. You can request its report.',
  canvas_out_of_sync:
    'The canvas changed since it was last saved. Resolve the canvas conflict, then send again.',
  connection_lost:
    'The connection was lost before the answer finished. Retry the turn.',
  canvas_not_saved:
    'The canvas could not be saved, so the message was not sent.',
}

function isKnown(code: string): code is KnownErrorCode {
  // `hasOwn`: "toString" or "__proto__" are not codes.
  return Object.hasOwn(ERROR_MESSAGES, code)
}

/** The message for `code`; an unknown code gets the generic text with the request ID. */
export function errorMessage(code: string, requestId?: string): string {
  if (isKnown(code)) return ERROR_MESSAGES[code]
  const generic = `Something went wrong (${code}). Reload the page and try again.`
  return requestId === undefined
    ? generic
    : `${generic} If it happens again, report request ID ${requestId}.`
}

const ACTION_HINTS: Partial<Record<UserAction, string>> = {
  // Not retryable: the account must change first, then the message is sent again.
  check_provider_account:
    'Check your provider account, then send your message again.',
  edit_input: 'Edit your message and send it again.',
  wait_and_retry: 'Wait a moment before you retry.',
}

/** An extra line for `user_action`, or `null` when the message already says it. */
export function actionHint(action: UserAction): string | null {
  return ACTION_HINTS[action] ?? null
}
