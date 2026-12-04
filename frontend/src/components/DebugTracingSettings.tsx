import { useEffect, useState } from 'react'
import {
  deleteDebugTraces,
  getDebugTracing,
  putDebugTracing,
} from '../api/debug'
import { ApiError } from '../api/http'

/** The backend's D6 `message` for an HTTP error; a fixed text otherwise. */
function errorText(caught: unknown): string {
  if (caught instanceof ApiError && caught.kind === 'http') {
    return caught.message
  }
  if (caught instanceof ApiError && caught.kind === 'invalid_response') {
    return 'The app sent an unexpected answer.'
  }
  return 'The request did not reach the app. Try again.'
}

/**
 * The debug tracing switch and "delete all traces" (M03 D11, D12; REA-50).
 *
 * The checkbox shows the server's state only. `enabled` is `null` until the
 * first GET answers, so there is no local default that could be wrong, and the
 * value is never written to browser storage.
 */
export default function DebugTracingSettings() {
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [saving, setSaving] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleted, setDeleted] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    // React's StrictMode runs effects twice in development; `ignore` drops the
    // answer of the first, discarded run.
    let ignore = false
    getDebugTracing().then(
      (value) => {
        if (!ignore) setEnabled(value)
      },
      (caught: unknown) => {
        if (!ignore) setError(errorText(caught))
      },
    )
    return () => {
      ignore = true
    }
  }, [])

  async function toggle(next: boolean) {
    const previous = enabled
    // Show the click at once; the server's answer then decides the final state.
    setEnabled(next)
    setSaving(true)
    setError(null)
    setDeleted(false)
    try {
      setEnabled(await putDebugTracing(next))
    } catch (caught) {
      setEnabled(previous)
      setError(errorText(caught))
    } finally {
      setSaving(false)
    }
  }

  async function deleteAll() {
    setConfirming(false)
    setDeleting(true)
    setError(null)
    setDeleted(false)
    try {
      await deleteDebugTraces()
      setDeleted(true)
    } catch (caught) {
      setError(errorText(caught))
    } finally {
      setDeleting(false)
    }
  }

  return (
    <section className="panel debug" aria-labelledby="debug-heading">
      <h2 id="debug-heading">Debug tracing</h2>
      <div className="debug-toggle">
        <input
          id="debug-tracing"
          type="checkbox"
          checked={enabled ?? false}
          disabled={enabled === null || saving}
          aria-describedby="debug-warning"
          onChange={(event) => void toggle(event.target.checked)}
        />
        <label htmlFor="debug-tracing">Debug tracing</label>
      </div>
      <p id="debug-warning" className="warning">
        Traces store the full interview content: prompts, candidate text and
        model output. They stay on this machine, in the local database. Tracing
        is off after every restart, and a change affects only later turns, not
        one already running.
      </p>

      <button
        type="button"
        disabled={deleting || confirming}
        onClick={() => {
          setDeleted(false)
          setConfirming(true)
        }}
      >
        Delete all debug traces
      </button>

      {confirming && (
        // Inline, like the finish confirmation in SessionControls: no modal
        // library (M00 D4), and it is testable like the rest of the page.
        <div
          className="confirm"
          role="dialog"
          aria-labelledby="debug-delete-title"
          aria-describedby="debug-delete-text"
        >
          <h3 id="debug-delete-title">Delete all debug traces?</h3>
          <p id="debug-delete-text">
            Every stored trace is deleted. Interviews, messages and usage are
            kept.
          </p>
          <button type="button" onClick={() => void deleteAll()}>
            Delete traces
          </button>
          <button
            type="button"
            onClick={() => {
              setConfirming(false)
            }}
          >
            Cancel
          </button>
        </div>
      )}

      {deleted && <p role="status">All debug traces were deleted.</p>}
      {error !== null && <p role="alert">{error}</p>}
    </section>
  )
}
