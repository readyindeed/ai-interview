// Streaming a turn (M01 D8) over `fetch` and a hand-written SSE parser.
//
// Why not `EventSource`? It can only send GET requests without a body or custom
// headers, and a turn is a POST with a JSON body and the `X-App-Request` CSRF
// header. So we read the response body as a `ReadableStream` and parse the
// Server-Sent Events format ourselves.
//
// The format, in short: a stream of lines. `field: value` lines build up one
// message; an empty line ends it. `data` may appear on several lines (joined
// with "\n"). Lines that start with ":" are comments, which the backend sends
// as keep-alives every 15 s. Chunks from the network can split a message, or
// even a line, anywhere, so the parser buffers until it sees a line ending.

import {
  ApiError,
  MUTATION_HEADERS,
  errorFromResponse,
  isObject,
  requestIdOf,
} from './http'
import type {
  CallUsage,
  ExitReason,
  Phase,
  SessionStateView,
  UsageTotals,
} from './interview'

/** One raw SSE message. `event` is "message" when the server named none. */
export interface SseMessage {
  event: string
  id: string | undefined
  data: string
}

export class SseParser {
  private buffer = ''
  private event = ''
  private id: string | undefined = undefined
  private dataLines: string[] = []

  /** Adds decoded text and returns every message it completed. */
  feed(text: string): SseMessage[] {
    this.buffer += text
    const messages: SseMessage[] = []
    for (;;) {
      const end = this.buffer.search(/[\r\n]/)
      if (end === -1) break
      // A "\r" at the very end may be the first half of "\r\n": wait for more.
      if (this.buffer[end] === '\r' && end === this.buffer.length - 1) break
      const line = this.buffer.slice(0, end)
      const width = this.buffer.startsWith('\r\n', end) ? 2 : 1
      this.buffer = this.buffer.slice(end + width)
      const message = this.line(line)
      if (message !== null) messages.push(message)
    }
    return messages
  }

  private line(line: string): SseMessage | null {
    if (line === '') return this.dispatch()
    if (line.startsWith(':')) return null // comment (keep-alive)
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'data') this.dataLines.push(value)
    else if (field === 'event') this.event = value
    else if (field === 'id') this.id = value
    // Other fields (`retry`, unknown ones) are ignored, as the spec says.
    return null
  }

  private dispatch(): SseMessage | null {
    const message =
      this.dataLines.length === 0
        ? null
        : {
            event: this.event === '' ? 'message' : this.event,
            id: this.id,
            data: this.dataLines.join('\n'),
          }
    this.event = ''
    this.id = undefined
    this.dataLines = []
    return message
  }
}

// --- The D8 envelope ----------------------------------------------------------

export type UserAction =
  | 'configure_key'
  | 'check_provider_account'
  | 'edit_input'
  | 'retry'
  | 'wait_and_retry'
  | 'none'

export interface TurnErrorData {
  code: string
  /** Fixed text written for users: never provider or exception text. */
  message: string
  retryable: boolean
  user_action: UserAction
}

interface Envelope<T extends string, D> {
  type: T
  seq: number
  turn_id: string
  data: D
}

/** A committed phase exit (M02 D11). Sent only after the commit. */
export interface PhaseChangedData {
  from: Phase
  to: Phase
  exit_reason: Exclude<ExitReason, 'early_finish'>
  unmet_count: number
}

// The M02 order (D11):
//   turn_started → decision_started → response_started → message_delta*
//   → usage_updated* → phase_changed? → session_state → turn_completed
// or `error` instead of everything after the failure point.
export type TurnEvent =
  | Envelope<'turn_started', { session_id: string; attempt: number }>
  | Envelope<'decision_started', Record<string, never>>
  | Envelope<'response_started', Record<string, never>>
  | Envelope<'message_delta', { text: string }>
  | Envelope<'usage_updated', { call: CallUsage; session_totals: UsageTotals }>
  | Envelope<'phase_changed', PhaseChangedData>
  | Envelope<'session_state', SessionStateView>
  | Envelope<
      'turn_completed',
      { assistant_message_id: string; state_version?: number }
    >
  | Envelope<'error', TurnErrorData>

const KNOWN_TYPES = new Set<string>([
  'turn_started',
  'decision_started',
  'response_started',
  'message_delta',
  'usage_updated',
  'phase_changed',
  'session_state',
  'turn_completed',
  'error',
])

/**
 * The typed event in one SSE message, or `null` for an event type this client
 * does not know (a newer backend may add types; they are skipped).
 *
 * Only the envelope is checked here. The backend validates every payload with
 * Pydantic before sending it, so the `data` fields are trusted to match D8.
 */
export function parseTurnEvent(message: SseMessage): TurnEvent | null {
  if (!KNOWN_TYPES.has(message.event)) return null
  let body: unknown
  try {
    body = JSON.parse(message.data)
  } catch {
    throw new ApiError('invalid_response', 'a turn event was not JSON')
  }
  if (
    !isObject(body) ||
    body.type !== message.event ||
    typeof body.seq !== 'number' ||
    typeof body.turn_id !== 'string' ||
    !isObject(body.data)
  ) {
    throw new ApiError('invalid_response', 'a turn event had an unknown shape')
  }
  return body as unknown as TurnEvent
}

/** `turn_completed` and `error` end a turn's stream (D8). */
export function isTerminal(event: TurnEvent): boolean {
  return event.type === 'turn_completed' || event.type === 'error'
}

// --- Streaming a turn ----------------------------------------------------------

export type StreamOutcome =
  | { kind: 'completed' }
  /** `requestId`: the turn request's `X-Request-ID`, if it sent one (REA-88). */
  | { kind: 'error'; error: TurnErrorData; requestId?: string }
  /** The user pressed Stop (the fetch was aborted). Not an error. */
  | { kind: 'aborted' }
  /** The stream ended without a terminal event, for example a lost connection. */
  | { kind: 'disconnected' }

interface StreamOptions {
  signal: AbortSignal
  onEvent: (event: TurnEvent) => void
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

/**
 * POST to a turn route and call `onEvent` for every event, in order.
 *
 * A refusal before the stream starts (404, 409, 422 with the D6 JSON body)
 * throws an `ApiError` with the backend's `code` and message. Everything after
 * that is reported by the returned outcome.
 */
export async function streamTurn(
  path: string,
  body: unknown,
  { signal, onEvent }: StreamOptions,
): Promise<StreamOutcome> {
  let response: Response
  try {
    response = await fetch(path, {
      method: 'POST',
      headers: { ...MUTATION_HEADERS, Accept: 'text/event-stream' },
      body: body === null ? undefined : JSON.stringify(body),
      signal,
    })
  } catch (error) {
    if (isAbort(error) || signal.aborted) return { kind: 'aborted' }
    throw new ApiError('network', `${path} could not be reached`)
  }
  if (!response.ok) throw await errorFromResponse(path, response)
  if (response.body === null) return { kind: 'disconnected' }

  const reader = response.body.getReader()
  // `stream: true` keeps a multi-byte character that was split between two
  // chunks until its second half arrives.
  const decoder = new TextDecoder()
  const parser = new SseParser()
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) return { kind: 'disconnected' }
      for (const message of parser.feed(
        decoder.decode(value, { stream: true }),
      )) {
        const event = parseTurnEvent(message)
        if (event === null) continue
        onEvent(event)
        if (event.type === 'error') {
          const requestId = requestIdOf(response)
          return requestId === undefined
            ? { kind: 'error', error: event.data }
            : { kind: 'error', error: event.data, requestId }
        }
        if (event.type === 'turn_completed') return { kind: 'completed' }
      }
    }
  } catch (error) {
    if (isAbort(error) || signal.aborted) return { kind: 'aborted' }
    if (error instanceof ApiError) throw error
    return { kind: 'disconnected' }
  } finally {
    // Stop reading: after a terminal event nothing else matters, and on an
    // error or abort this releases the connection.
    reader.cancel().catch(() => undefined)
  }
}
