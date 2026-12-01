import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../api/http'
import {
  type CallUsage,
  type Message,
  type SessionDetail,
  getSession,
  retryPath,
  turnPath,
} from '../api/interview'
import {
  type StreamOutcome,
  type TurnErrorData,
  type TurnEvent,
  streamTurn,
} from '../api/sse'
import SafeMarkdown from './SafeMarkdown'
import UsageDisplay from './UsageDisplay'

// The composer limit of the turn API (M01 D7).
const MAX_MESSAGE_CHARS = 8000

// After a turn that did not complete, the page asks the server what happened.
// Stop and a lost connection end the turn on the server only a moment later
// (best-effort cancellation), so while the latest turn is still `running` the
// page asks again, up to this many times.
const POLL_ATTEMPTS = 10
const POLL_DELAY_MS = 500

/** The body of `POST .../turns`. */
interface TurnBody {
  client_turn_id: string
  content: string
}

/** What the page shows under the transcript after a turn that did not complete. */
type Notice =
  | { kind: 'error'; error: TurnErrorData }
  | { kind: 'stopped' }
  /** The server still reports the turn as running after polling. */
  | { kind: 'still_running' }
  | null

type Phase = 'idle' | 'streaming' | 'syncing'

const CONNECTION_LOST: TurnErrorData = {
  code: 'connection_lost',
  message:
    'The connection was lost before the answer finished. Retry the turn.',
  retryable: true,
  user_action: 'retry',
}

/** A refusal before the stream started (JSON 4xx), in the error event's shape. */
function refusal(error: ApiError): TurnErrorData {
  if (error.code === 'turn_retry_required') {
    // A resent message the server already has as a failed or cancelled turn
    // (D7): the reload after this request finds that turn, and Retry then
    // uses the retry endpoint for it.
    return {
      code: error.code,
      message: error.message,
      retryable: true,
      user_action: 'retry',
    }
  }
  return {
    code: error.code ?? 'http_error',
    message: error.message,
    retryable: false,
    user_action:
      error.code === 'provider_key_missing' ? 'configure_key' : 'none',
  }
}

const ACTION_HINTS: Partial<Record<TurnErrorData['user_action'], string>> = {
  check_provider_account: 'Check your provider account, then retry.',
  edit_input: 'Edit your message and send it again.',
  wait_and_retry: 'Wait a moment before you retry.',
}

const RELOAD_FAILED =
  'The session could not be reloaded. Check that the app is running.'

/**
 * A message shown before the server's copy could be loaded. Its id is local
 * (`local-…`); the next successful load replaces the whole transcript.
 */
function localMessage(
  clientTurnId: string,
  role: Message['role'],
  content: string,
): Message {
  return {
    id: `local-${role}-${clientTurnId}`,
    turn_id: '',
    role,
    content,
    created_at: '',
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

interface Props {
  sessionId: string
  /** Shows the provider settings (for a `configure_key` error). */
  onConfigureKey: () => void
  /** Tests shorten the wait between status checks. */
  pollDelayMs?: number
}

export default function ChatView({
  sessionId,
  onConfigureKey,
  pollDelayMs = POLL_DELAY_MS,
}: Props) {
  const [detail, setDetail] = useState<SessionDetail | null>(null)
  // Set when a session load fails. The chat stays usable; a button reloads.
  const [reloadError, setReloadError] = useState<string | null>(null)
  const [input, setInput] = useState('')
  const [phase, setPhase] = useState<Phase>('idle')
  // The candidate message and the answer so far, until the transcript is reloaded.
  const [shownMessage, setShownMessage] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState<Notice>(null)
  const [lastCall, setLastCall] = useState<CallUsage | null>(null)
  // A message whose fate is unknown: the request failed before any answer, and
  // the server has no turn with this id. Resending it keeps the same
  // client_turn_id, so the server can never store it twice.
  const [unsent, setUnsent] = useState<TurnBody | null>(null)
  // The client_turn_id of the turn the page last ran, and how its stream
  // ended, for "Check again".
  const [lastClientTurnId, setLastClientTurnId] = useState<string | null>(null)
  const [lastOutcome, setLastOutcome] = useState<StreamOutcome | null>(null)
  // Stop calls abort() on this controller; it belongs to the running request.
  const abortRef = useRef<AbortController | null>(null)
  const aliveRef = useRef(true)
  // Read through a function: TypeScript would otherwise assume the value
  // cannot change across an `await`, but unmounting changes it.
  const isAlive = () => aliveRef.current

  // First load. `ignore` drops a late answer after the session changed.
  useEffect(() => {
    let ignore = false
    getSession(sessionId).then(
      (loaded) => {
        if (!ignore) setDetail(loaded)
      },
      () => {
        if (!ignore) setReloadError(RELOAD_FAILED)
      },
    )
    return () => {
      ignore = true
    }
  }, [sessionId])

  // When the view goes away: abort a running stream and stop polling.
  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      abortRef.current?.abort()
    }
  }, [])

  /**
   * Reload the session; while its latest turn is still `running`, wait and
   * reload again (up to POLL_ATTEMPTS). Returns `null` if a load failed.
   */
  async function reconcile(): Promise<SessionDetail | null> {
    let attempt = 0
    while (isAlive()) {
      attempt += 1
      let loaded: SessionDetail
      try {
        loaded = await getSession(sessionId)
      } catch {
        if (isAlive()) setReloadError(RELOAD_FAILED)
        return null
      }
      if (!isAlive()) break
      setDetail(loaded)
      setReloadError(null)
      if (
        loaded.turns.at(-1)?.status !== 'running' ||
        attempt >= POLL_ATTEMPTS
      ) {
        return loaded
      }
      await sleep(pollDelayMs)
    }
    return null
  }

  /** Decide what the page shows, from the stream's outcome and the server's state. */
  function settle(
    outcome: StreamOutcome,
    loaded: SessionDetail | null,
    clientTurnId: string | null,
    sent: TurnBody | null,
    started: boolean,
  ) {
    const serverTurn =
      clientTurnId === null
        ? undefined
        : loaded?.turns.find((t) => t.client_turn_id === clientTurnId)
    // When the server knows the turn (it sent `turn_started`, or the reloaded
    // session has it), a retry goes through the retry endpoint. Otherwise keep
    // the body to resend it with the same id.
    if (sent !== null) {
      setUnsent(started || serverTurn !== undefined ? null : sent)
    }

    if (outcome.kind === 'completed' || serverTurn?.status === 'completed') {
      setUnsent(null)
      setInput('')
      setNotice(null)
    } else if (loaded?.turns.at(-1)?.status === 'running') {
      // Any running turn blocks the session, not only the one we sent.
      setNotice({ kind: 'still_running' })
    } else if (outcome.kind === 'aborted') {
      setNotice({ kind: 'stopped' })
    } else if (outcome.kind === 'disconnected') {
      setNotice({ kind: 'error', error: CONNECTION_LOST })
    } else {
      setNotice({ kind: 'error', error: outcome.error })
    }
  }

  function handleEvent(event: TurnEvent) {
    if (event.type === 'message_delta') {
      setDraft((text) => text + event.data.text)
    } else if (event.type === 'usage_updated') {
      setLastCall(event.data.call)
      const totals = event.data.session_totals
      setDetail((current) =>
        current ? { ...current, usage_totals: totals } : current,
      )
    }
  }

  /** Run one turn request: a new message (`sent`) or a retry (`sent` null). */
  async function run(
    path: string,
    sent: TurnBody | null,
    clientTurnId: string | null,
  ) {
    const controller = new AbortController()
    abortRef.current = controller
    setPhase('streaming')
    setNotice(null)
    setDraft('')
    setShownMessage(sent?.content ?? null)
    setLastClientTurnId(clientTurnId)
    let started = false
    // The answer text, also kept here: `draft` state is not readable from this
    // function after an await (it sees the value of its own render).
    let answer = ''
    let outcome: StreamOutcome
    try {
      outcome = await streamTurn(path, sent, {
        signal: controller.signal,
        onEvent: (event) => {
          if (event.type === 'turn_started') started = true
          if (event.type === 'message_delta') answer += event.data.text
          handleEvent(event)
        },
      })
    } catch (error) {
      // A JSON refusal is a known answer. Anything else (no answer at all)
      // leaves the outcome unknown until the server is asked below.
      outcome =
        error instanceof ApiError && error.kind === 'http'
          ? { kind: 'error', error: refusal(error) }
          : { kind: 'disconnected' }
    }
    abortRef.current = null
    if (!isAlive()) return
    setLastOutcome(outcome)
    setPhase('syncing')
    // The stored session is the truth: it has the candidate message (stored
    // before the stream started), the turn's final status and, after success,
    // the assistant message.
    const loaded = await reconcile()
    if (!isAlive()) return
    setPhase('idle')
    if (loaded === null && outcome.kind === 'completed') {
      // The server committed the turn, but the reload failed. Keep the answer
      // (and a new message) on screen until the next successful load replaces
      // `detail`, instead of letting a finished answer vanish (REA-111). A
      // retried turn's message is already in the transcript.
      const key = clientTurnId ?? crypto.randomUUID()
      const kept = [
        ...(sent !== null
          ? [localMessage(key, 'candidate', sent.content)]
          : []),
        localMessage(key, 'assistant', answer),
      ]
      setDetail((current) =>
        current
          ? { ...current, messages: [...current.messages, ...kept] }
          : current,
      )
    }
    setShownMessage(null)
    setDraft('')
    settle(outcome, loaded, clientTurnId, sent, started)
  }

  function handleSend(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault()
    const content = input.trim()
    if (content.length === 0 || content.length > MAX_MESSAGE_CHARS) return
    // A new id per message, except when the same text is sent again after an
    // unknown outcome: the backend then recognises the resent request.
    const sent: TurnBody =
      unsent !== null && unsent.content === content
        ? unsent
        : { client_turn_id: crypto.randomUUID(), content }
    void run(turnPath(sessionId), sent, sent.client_turn_id)
  }

  const lastTurn = detail?.turns.at(-1)
  const retryableTurn =
    lastTurn &&
    (lastTurn.status === 'failed' || lastTurn.status === 'cancelled')
      ? lastTurn
      : null

  function handleRetry() {
    if (unsent !== null) {
      // The server never stored this message: send it again, same id.
      void run(turnPath(sessionId), unsent, unsent.client_turn_id)
    } else if (retryableTurn !== null) {
      // Retry targets the latest turn when it failed or was stopped (D7).
      void run(
        retryPath(sessionId, retryableTurn.id),
        null,
        retryableTurn.client_turn_id,
      )
    }
  }

  async function handleCheckAgain() {
    setPhase('syncing')
    const loaded = await reconcile()
    if (!isAlive()) return
    setPhase('idle')
    if (loaded !== null) {
      // Settle with how the stream really ended (Stop stays "stopped"), not a
      // made-up lost connection (REA-111).
      settle(
        lastOutcome ?? { kind: 'disconnected' },
        loaded,
        lastClientTurnId,
        null,
        true,
      )
    }
  }

  async function handleReload() {
    let loaded: SessionDetail
    try {
      loaded = await getSession(sessionId)
    } catch {
      if (isAlive()) setReloadError(RELOAD_FAILED)
      return
    }
    if (!isAlive()) return
    setDetail(loaded)
    setReloadError(null)
    // A kept message may be on the server after all (its request was stored,
    // but the answer and the reload after it were lost). Match it by
    // client_turn_id so Retry takes the right path, as after a send.
    if (unsent !== null) {
      settle(
        { kind: 'disconnected' },
        loaded,
        unsent.client_turn_id,
        unsent,
        false,
      )
    }
  }

  const reloadAlert = reloadError !== null && (
    <div className="error" role="alert">
      <p>{reloadError}</p>
      <button type="button" onClick={() => void handleReload()}>
        Reload session
      </button>
    </div>
  )

  if (detail === null) {
    return reloadAlert || <p>Loading the session…</p>
  }

  const busy = phase !== 'idle'
  const trimmed = input.trim().length
  const canSend = !busy && trimmed > 0 && trimmed <= MAX_MESSAGE_CHARS
  const canRetry =
    !busy &&
    (unsent !== null || retryableTurn !== null) &&
    (notice?.kind === 'stopped' ||
      (notice?.kind === 'error' && notice.error.retryable))

  return (
    <div className="chat">
      {reloadAlert}
      <section className="transcript" aria-label="Transcript">
        {detail.messages.map((message) => (
          <article
            key={message.id}
            className={`message message-${message.role}`}
          >
            <h3>{message.role === 'candidate' ? 'You' : 'Interviewer'}</h3>
            {message.role === 'candidate' ? (
              // Candidate text stays plain: no Markdown, no HTML (D13).
              <p className="message-text">{message.content}</p>
            ) : (
              <div className="message-markdown">
                <SafeMarkdown>{message.content}</SafeMarkdown>
              </div>
            )}
          </article>
        ))}
        {shownMessage !== null && (
          <article className="message message-candidate">
            <h3>You</h3>
            <p className="message-text">{shownMessage}</p>
          </article>
        )}
        {phase === 'streaming' && (
          <article className="message message-assistant" aria-busy="true">
            <h3>Interviewer</h3>
            {/* Rendered as it streams, so the text does not change style on commit. */}
            <div className="message-markdown">
              <SafeMarkdown>{draft}</SafeMarkdown>
            </div>
          </article>
        )}
      </section>

      {phase === 'syncing' && (
        <p className="notice">Checking the turn on the server…</p>
      )}
      {notice?.kind === 'stopped' && (
        <p className="notice">You stopped the answer. Retry to ask again.</p>
      )}
      {notice?.kind === 'still_running' && !busy && (
        <div className="notice">
          <p>The server is still finishing the last turn.</p>
          <button type="button" onClick={() => void handleCheckAgain()}>
            Check again
          </button>
        </div>
      )}
      {notice?.kind === 'error' && (
        <div className="error" role="alert">
          <p>{notice.error.message}</p>
          {ACTION_HINTS[notice.error.user_action] !== undefined && (
            <p>{ACTION_HINTS[notice.error.user_action]}</p>
          )}
          {notice.error.user_action === 'configure_key' && (
            <button type="button" onClick={onConfigureKey}>
              Open provider settings
            </button>
          )}
        </div>
      )}
      {canRetry && (
        <button type="button" onClick={handleRetry}>
          Retry
        </button>
      )}

      <form className="composer" onSubmit={handleSend}>
        <label htmlFor="composer-input">Your message</label>
        <textarea
          id="composer-input"
          value={input}
          disabled={busy}
          rows={4}
          onChange={(event) => {
            setInput(event.target.value)
          }}
        />
        <p className="hint">
          {trimmed > MAX_MESSAGE_CHARS
            ? `Too long: ${String(trimmed)} of ${String(MAX_MESSAGE_CHARS)} characters.`
            : `${String(trimmed)} / ${String(MAX_MESSAGE_CHARS)}`}
        </p>
        {phase === 'streaming' ? (
          <button type="button" onClick={() => abortRef.current?.abort()}>
            Stop
          </button>
        ) : (
          <button type="submit" disabled={!canSend}>
            Send
          </button>
        )}
      </form>

      <UsageDisplay totals={detail.usage_totals} lastCall={lastCall} />
    </div>
  )
}
