import { useState } from 'react'
import { ApiError } from '../api/http'
import {
  type SessionStateView,
  finishSession,
  pauseSession,
  resumeSession,
} from '../api/interview'

const CONFLICT_MESSAGE =
  'The session changed in the meantime. The page now shows its current state; try again.'

interface Props {
  sessionId: string
  /** The committed state; the buttons send its `state_version` (D7). */
  state: SessionStateView
  /** True while a turn runs: pause, resume and finish need no running turn. */
  disabled: boolean
  /** The server's answer to a successful call. */
  onState: (state: SessionStateView) => void
  /** Reloads `GET .../state` after a refusal, so the page shows the truth. */
  onReload: () => Promise<void>
}

/**
 * Pause, Resume and Finish (M02 D12). Nothing changes on screen until the
 * server answers: the new state comes from its response, never from a guess.
 *
 * Any refusal (409 `state_conflict`, `turn_in_progress`, `session_completed`,
 * ...) means the page's view was out of date, so it reloads the state and
 * says so. The user then decides again with the current state.
 */
export default function SessionControls({
  sessionId,
  state,
  disabled,
  onState,
  onReload,
}: Props) {
  const [pending, setPending] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function call(
    request: (id: string, version: number) => Promise<SessionStateView>,
  ) {
    setPending(true)
    setError(null)
    try {
      onState(await request(sessionId, state.state_version))
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === 'state_conflict') {
        setError(CONFLICT_MESSAGE)
      } else if (failure instanceof ApiError && failure.kind === 'http') {
        setError(failure.message) // the backend's fixed, user-facing text
      } else {
        setError('The request did not reach the app. Try again.')
      }
      await onReload()
    } finally {
      setPending(false)
    }
  }

  const off = disabled || pending
  const paused = state.status === 'paused'

  return (
    <div className="session-controls">
      {paused ? (
        <button
          type="button"
          disabled={off}
          onClick={() => void call(resumeSession)}
        >
          Resume
        </button>
      ) : (
        <button
          type="button"
          disabled={off}
          onClick={() => void call(pauseSession)}
        >
          Pause
        </button>
      )}
      <button
        type="button"
        disabled={off}
        onClick={() => {
          setConfirming(true)
        }}
      >
        Finish interview
      </button>

      {confirming && (
        // An inline confirmation instead of a modal: no UI kit (M00 D4), and
        // `window.confirm` cannot be styled or tested like the rest of the page.
        <div
          className="confirm"
          role="dialog"
          aria-labelledby="finish-title"
          aria-describedby="finish-text"
        >
          <h3 id="finish-title">Finish the interview?</h3>
          <p id="finish-text">
            The interview ends now and cannot be continued. Finishing is not a
            score.
          </p>
          <button
            type="button"
            disabled={off}
            onClick={() => {
              setConfirming(false)
              void call(finishSession)
            }}
          >
            Finish now
          </button>
          <button
            type="button"
            onClick={() => {
              setConfirming(false)
            }}
          >
            Keep going
          </button>
        </div>
      )}

      {error !== null && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  )
}
