import { useEffect, useRef, useState } from 'react'
import { actionHint, errorMessage } from '../api/errorMessages'
import { ApiError } from '../api/http'
import {
  type CallUsage,
  type Message,
  type SessionDetail,
  type SessionStateView,
  getSession,
  getSessionState,
  retryPath,
  turnPath,
} from '../api/interview'
import {
  type PhaseChangedData,
  type StreamOutcome,
  type TurnErrorData,
  type TurnEvent,
  streamTurn,
} from '../api/sse'
import { versionFromEtag } from '../canvas/api'
import { FlushError } from '../canvas/autosave'
import CompletedSummary from './CompletedSummary'
import PhaseStepper from './PhaseStepper'
import SafeMarkdown from './SafeMarkdown'
import SessionControls from './SessionControls'
import UsageDisplay from './UsageDisplay'
import { phaseLabel } from './phaseLabels'

// The composer limit of the turn API (M01 D7).
const MAX_MESSAGE_CHARS = 8000

// After a turn that did not complete, the page asks the server what happened.
// Stop and a lost connection end the turn on the server only a moment later
// (best-effort cancellation), so while the latest turn is still `running` the
// page asks again, up to this many times.
const POLL_ATTEMPTS = 10
const POLL_DELAY_MS = 500

// While the session is active and no turn runs, the page asks for the state
// this often. Only the soft-target notice depends on it: the phase changes
// only through a turn, whose `session_state` event arrives anyway.
const STATE_POLL_MS = 30_000

/** The body of `POST .../turns`. */
interface TurnBody {
  client_turn_id: string
  content: string
  /** The canvas version saved by the flush before sending (M04 D10). */
  canvas_version?: number
}

/** What the page shows under the transcript after a turn that did not complete. */
type Notice =
  /** `requestId`: shown with an unknown code (REA-88). */
  | { kind: 'error'; error: TurnErrorData; requestId?: string }
  | { kind: 'stopped' }
  /** The server still reports the turn as running after polling. */
  | { kind: 'still_running' }
  | null

// `saving`: the canvas is flushed before a new message is sent (M04 D10).
type Phase = 'idle' | 'saving' | 'streaming' | 'syncing'

// The page's own errors. Their text is in `errorMessages.ts`, as for every
// code; `message` is only filled in to match the error event's shape.
const CONNECTION_LOST: TurnErrorData = {
  code: 'connection_lost',
  message: errorMessage('connection_lost'),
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

/**
 * Why a turn was not sent: the canvas flush before it failed. `message` keeps
 * the canvas's own reason (conflict, invalid graph, ...), which says how to
 * recover; it is shown under the mapped text.
 */
function canvasNotSaved(error: unknown): TurnErrorData {
  return {
    code: 'canvas_not_saved',
    message: error instanceof FlushError ? error.message : '',
    retryable: false,
    user_action: 'none',
  }
}

function isOutOfSync(error: unknown): error is ApiError {
  return error instanceof ApiError && error.code === 'canvas_out_of_sync'
}

function isOutdated(error: unknown): error is ApiError {
  return error instanceof ApiError && error.code === 'session_outdated'
}

function noop() {
  // No report view to open (tests of the chat alone).
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

interface Props {
  sessionId: string
  /** Shows the provider settings (for a `configure_key` error). */
  onConfigureKey: () => void
  /**
   * Told the committed session status whenever it changes, and `null` while
   * it is unknown. The page uses it to lock the canvas once the interview is
   * completed (REA-55).
   */
  onStatusChange?: (status: SessionStateView['status'] | null) => void
  /**
   * Saves the canvas now and resolves its version, which the turn sends as
   * `canvas_version` (M04 D10). Rejects with a `FlushError` when the canvas
   * cannot be saved; the message is then not sent. Without it (tests of the
   * chat alone) turns are sent without `canvas_version`.
   */
  flushCanvas?: () => Promise<number>
  /** Why the canvas blocks sending now (conflict, problems, not loaded). */
  canvasBlockReason?: string | null
  /** A turn stayed `canvas_out_of_sync` after its one resubmit. */
  onCanvasOutOfSync?: (serverVersion: number | null) => void
  /** Shows the session's report view (M06, REA-73). */
  onOpenReport?: () => void
  /** Tests shorten the wait between status checks. */
  pollDelayMs?: number
  /** Tests shorten the interval of the idle state poll. */
  statePollMs?: number
}

export default function ChatView({
  sessionId,
  onConfigureKey,
  onOpenReport,
  onStatusChange,
  flushCanvas,
  canvasBlockReason = null,
  onCanvasOutOfSync,
  pollDelayMs = POLL_DELAY_MS,
  statePollMs = STATE_POLL_MS,
}: Props) {
  const [detail, setDetail] = useState<SessionDetail | null>(null)
  // The committed phase and lifecycle state (M02 D12). It changes only from a
  // `session_state` event, `GET .../state` or a lifecycle call's answer: the
  // page never moves the stepper on its own.
  const [sessionState, setSessionState] = useState<SessionStateView | null>(
    null,
  )
  // Set by `decision_started`, cleared by `response_started` (D11): the
  // decision itself is never shown, only that the interviewer is thinking.
  const [thinking, setThinking] = useState(false)
  // The last committed phase change, shown as a short notice until the next turn.
  const [phaseNotice, setPhaseNotice] = useState<PhaseChangedData | null>(null)
  // A session stored before M02 has no state (409 `session_outdated`, D12):
  // its transcript stays readable, but it cannot be continued. The backend's
  // message is kept here.
  const [outdated, setOutdated] = useState<string | null>(null)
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
  // Counts every state the page applied, and every turn it started. A poll
  // applies its answer only if this did not change while it waited, so an
  // older answer never overwrites a newer state (a pause, a committed turn).
  const stateGenRef = useRef(0)

  /** Show a state from an event, a lifecycle answer or a reload. */
  function applyState(view: SessionStateView) {
    stateGenRef.current += 1
    setSessionState(view)
  }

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
    getSessionState(sessionId).then(
      (loaded) => {
        if (ignore) return
        stateGenRef.current += 1
        setSessionState(loaded)
      },
      (error: unknown) => {
        if (ignore) return
        if (isOutdated(error)) setOutdated(errorMessage('session_outdated'))
        else setReloadError(RELOAD_FAILED)
      },
    )
    return () => {
      ignore = true
    }
  }, [sessionId])

  // Tell the parent about each status change. The state is set in several
  // places (load, events, lifecycle answers, polls); one effect covers all.
  const status = sessionState?.status ?? null
  useEffect(() => {
    onStatusChange?.(status)
  }, [status, onStatusChange])

  // When the view goes away: abort a running stream and stop polling.
  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      abortRef.current?.abort()
    }
  }, [])

  // The idle state poll: only an active session advances its clock, so only
  // then can `over_soft_target` change without a turn. A failed poll stays
  // quiet; the next one tries again.
  const shouldPoll =
    sessionState?.status === 'active' && phase === 'idle' && outdated === null
  useEffect(() => {
    if (!shouldPoll) return
    const timer = setInterval(() => {
      const gen = stateGenRef.current
      getSessionState(sessionId).then(
        (loaded) => {
          if (!aliveRef.current || stateGenRef.current !== gen) return
          stateGenRef.current += 1
          setSessionState(loaded)
        },
        () => undefined,
      )
    }, statePollMs)
    return () => {
      clearInterval(timer)
    }
  }, [shouldPoll, sessionId, statePollMs])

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

  /** Reload the committed state (after anything but a completed turn). */
  async function reloadState(): Promise<void> {
    try {
      const loaded = await getSessionState(sessionId)
      if (isAlive()) applyState(loaded)
    } catch (error) {
      if (!isAlive()) return
      if (isOutdated(error)) setOutdated(errorMessage('session_outdated'))
      else setReloadError(RELOAD_FAILED)
    }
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
      setNotice({
        kind: 'error',
        error: outcome.error,
        requestId: outcome.requestId,
      })
    }
  }

  function handleEvent(event: TurnEvent) {
    if (event.type === 'decision_started') {
      setThinking(true)
    } else if (event.type === 'response_started') {
      setThinking(false)
    } else if (event.type === 'session_state') {
      applyState(event.data)
    } else if (event.type === 'phase_changed') {
      setPhaseNotice(event.data)
    } else if (event.type === 'message_delta') {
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
    stateGenRef.current += 1 // a poll that is still out is now too old
    setPhase('streaming')
    setNotice(null)
    setPhaseNotice(null)
    setThinking(false)
    setDraft('')
    setShownMessage(sent?.content ?? null)
    setLastClientTurnId(clientTurnId)
    let started = false
    // The answer text, also kept here: `draft` state is not readable from this
    // function after an await (it sees the value of its own render).
    let answer = ''
    let outcome: StreamOutcome
    // A new message refused with `canvas_out_of_sync` (the draft moved on
    // between the flush and the request, for example a save that was already
    // running) is flushed once more and sent once more, with the same
    // client_turn_id, so the server's idempotency still applies (D10).
    let body = sent
    let resubmitted = false
    for (;;) {
      try {
        outcome = await streamTurn(path, body, {
          signal: controller.signal,
          onEvent: (event) => {
            if (event.type === 'turn_started') started = true
            if (event.type === 'message_delta') answer += event.data.text
            handleEvent(event)
          },
        })
      } catch (error) {
        if (
          isOutOfSync(error) &&
          body !== null &&
          flushCanvas !== undefined &&
          !resubmitted
        ) {
          resubmitted = true
          try {
            body = { ...body, canvas_version: await flushCanvas() }
          } catch (flushError) {
            outcome = { kind: 'error', error: canvasNotSaved(flushError) }
            break
          }
          if (!isAlive()) return
          continue
        }
        if (isOutOfSync(error)) {
          // Still out of sync: the draft was saved somewhere else. The
          // canvas shows its conflict banner, so the candidate can choose.
          onCanvasOutOfSync?.(versionFromEtag(error.etag))
        }
        // A JSON refusal is a known answer. Anything else (no answer at all)
        // leaves the outcome unknown until the server is asked below.
        outcome =
          error instanceof ApiError && error.kind === 'http'
            ? {
                kind: 'error',
                error: refusal(error),
                requestId: error.requestId,
              }
            : { kind: 'disconnected' }
      }
      break
    }
    abortRef.current = null
    if (!isAlive()) return
    setThinking(false)
    setLastOutcome(outcome)
    setPhase('syncing')
    // The stored session is the truth: it has the candidate message (stored
    // before the stream started), the turn's final status and, after success,
    // the assistant message.
    const loaded = await reconcile()
    // A completed turn sent its `session_state`. After anything else the
    // server may still have changed (a refusal because the session was paused
    // elsewhere, or a commit whose events were lost), so ask it.
    if (outcome.kind !== 'completed') await reloadState()
    if (!isAlive()) return
    setPhase('idle')
    if (loaded === null && outcome.kind === 'completed') {
      // The server committed the turn, but the reload failed. Keep the answer
      // (and a new message) on screen until the next successful load replaces
      // `detail`, instead of letting a finished answer vanish (REA-111). A
      // retried turn's message is already in the transcript.
      const key = clientTurnId ?? crypto.randomUUID()
      const kept = [
        ...(body !== null
          ? [localMessage(key, 'candidate', body.content)]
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
    settle(outcome, loaded, clientTurnId, body, started)
  }

  /**
   * Send a new message: flush the canvas first and send the version it saved
   * as `canvas_version` (M04 D10). If the canvas cannot be saved, nothing is
   * sent and the reason is shown; the text stays in the composer.
   */
  async function submit(base: TurnBody) {
    let body = base
    if (flushCanvas !== undefined) {
      setPhase('saving')
      setNotice(null)
      try {
        // A message sent again after an unknown outcome is flushed again:
        // the canvas may have changed since.
        body = { ...base, canvas_version: await flushCanvas() }
      } catch (error) {
        if (!isAlive()) return
        setPhase('idle')
        setNotice({ kind: 'error', error: canvasNotSaved(error) })
        return
      }
      if (!isAlive()) return
    }
    await run(turnPath(sessionId), body, body.client_turn_id)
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
    void submit(sent)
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
      void submit(unsent)
    } else if (retryableTurn !== null) {
      // Retry targets the latest turn when it failed or was stopped (D7). It
      // needs no flush: the turn keeps the canvas frozen when it was first
      // sent (M04 D10).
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
    // The turn may have finished meanwhile, and a late commit may have moved
    // the phase or completed the interview. No `session_state` event reached
    // this page for it, so read the committed state now, not at the next poll.
    if (loaded !== null) await reloadState()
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
    await reloadState()
    if (!isAlive()) return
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

  if (detail === null || (sessionState === null && outdated === null)) {
    return reloadAlert || <p>Loading the session…</p>
  }

  const busy = phase !== 'idle'
  // Pause, resume and finish need no running turn (D7): not while this page
  // runs one, nor while the server still reports the latest turn as running.
  const turnRunning = busy || lastTurn?.status === 'running'
  const active = sessionState?.status === 'active'
  const completed = sessionState?.status === 'completed'
  const trimmed = input.trim().length
  // The canvas can block a new message: it must be saved first (M04 D10).
  const canvasBlocked = flushCanvas !== undefined && canvasBlockReason !== null
  const canSend =
    !busy &&
    active &&
    !canvasBlocked &&
    trimmed > 0 &&
    trimmed <= MAX_MESSAGE_CHARS
  const canRetry =
    !busy &&
    active &&
    (unsent !== null ? !canvasBlocked : retryableTurn !== null) &&
    (notice?.kind === 'stopped' ||
      (notice?.kind === 'error' && notice.error.retryable))

  // M07 D5, D7: stored at creation; a session from before REA-77 has none.
  const capabilityWarnings = detail.session.capability_warnings ?? []

  return (
    <div className="chat">
      {reloadAlert}
      {capabilityWarnings.length > 0 && (
        <div
          role="note"
          aria-label="Model capability warnings"
          className="warning"
        >
          <p>This session runs on model capabilities that are not verified:</p>
          <ul>
            {capabilityWarnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
      {sessionState !== null && <PhaseStepper phases={sessionState.phases} />}
      {sessionState !== null && !completed && (
        <SessionControls
          sessionId={sessionId}
          state={sessionState}
          disabled={turnRunning}
          onState={applyState}
          onReload={reloadState}
        />
      )}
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
            {thinking && draft === '' ? (
              <p className="processing" role="status">
                Thinking…
              </p>
            ) : (
              <div className="message-markdown">
                <SafeMarkdown>{draft}</SafeMarkdown>
              </div>
            )}
          </article>
        )}
      </section>

      {phaseNotice !== null && (
        <p className="notice" role="status">
          Moved on to {phaseLabel(phaseNotice.to)}.
        </p>
      )}
      {sessionState?.status === 'paused' && (
        <p className="notice">
          The interview is paused. Its clock is stopped; resume to continue.
        </p>
      )}
      {active && sessionState.over_soft_target && (
        <p className="notice">
          This phase has run past its suggested time. Take the time you need, or
          ask to move on when you are ready.
        </p>
      )}

      {phase === 'saving' && (
        <p className="notice" role="status">
          Saving the canvas…
        </p>
      )}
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
          <p>{errorMessage(notice.error.code, notice.requestId)}</p>
          {notice.error.code === 'canvas_not_saved' &&
            notice.error.message !== '' && <p>{notice.error.message}</p>}
          {actionHint(notice.error.user_action) !== null && (
            <p>{actionHint(notice.error.user_action)}</p>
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

      {/* Once completed, the summary replaces the composer. A turn that is
          still finishing keeps its form (and Stop) until it ends. */}
      {outdated !== null ? (
        <p className="notice">{outdated}</p>
      ) : completed && !busy ? (
        <CompletedSummary
          state={sessionState}
          sessionId={sessionId}
          onOpenReport={onOpenReport ?? noop}
        />
      ) : (
        <form className="composer" onSubmit={handleSend}>
          <label htmlFor="composer-input">Your message</label>
          <textarea
            id="composer-input"
            value={input}
            disabled={busy || !active}
            rows={4}
            onChange={(event) => {
              setInput(event.target.value)
            }}
          />
          {canvasBlocked && active && !busy && (
            <p className="hint canvas-block">{canvasBlockReason}</p>
          )}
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
      )}

      <UsageDisplay totals={detail.usage_totals} lastCall={lastCall} />
    </div>
  )
}
