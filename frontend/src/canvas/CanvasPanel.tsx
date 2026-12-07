// Loads the canvas draft and saves it with an explicit "Save" button.
//
// The button is temporary: T06 replaces it with debounced autosave, retries
// and the conflict banner (M04 D9). Until then a failed save only shows the
// server's message and keeps the local changes; nothing is retried.
//
// This is the only canvas component that talks to the network. The editor
// below it gets the loaded document once and reports changes back.

import { useCallback, useEffect, useState } from 'react'
import { ApiError } from '../api/http'
import { getCanvas, putCanvas } from './api'
import CanvasEditor from './CanvasEditor'
import type { CanvasDocument } from './model'
import type { CanvasIssue } from './validation'

interface Props {
  sessionId: string
  /** True for a Completed session (or before its state is known). */
  readOnly: boolean
}

type Load =
  | { kind: 'loading' }
  | { kind: 'failed' }
  | { kind: 'ready'; initial: CanvasDocument }

/** The editor's latest content, when it differs from the saved draft. */
interface Pending {
  document: CanvasDocument
  issues: CanvasIssue[]
}

function problemCount(count: number): string {
  return `Fix ${String(count)} ${count === 1 ? 'problem' : 'problems'} before saving.`
}

export default function CanvasPanel({ sessionId, readOnly }: Props) {
  const [load, setLoad] = useState<Load>({ kind: 'loading' })
  // Bumped by "Load the canvas again" to run the load effect once more.
  const [attempt, setAttempt] = useState(0)
  // The version the next PUT sends as If-Match: from the GET, then from each
  // successful PUT.
  const [version, setVersion] = useState(0)
  const [pending, setPending] = useState<Pending | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  useEffect(() => {
    // `ignore` drops a late answer after the session changed or the panel
    // went away.
    let ignore = false
    getCanvas(sessionId).then(
      (draft) => {
        if (ignore) return
        setVersion(draft.version)
        setPending(null)
        setLoad({ kind: 'ready', initial: draft.document })
      },
      () => {
        if (!ignore) setLoad({ kind: 'failed' })
      },
    )
    return () => {
      ignore = true
    }
  }, [sessionId, attempt])

  // A stable function, so the editor's change effect does not re-run for it.
  const handleChange = useCallback(
    (document: CanvasDocument, issues: CanvasIssue[]) => {
      setPending({ document, issues })
      setSaveError(null)
    },
    [],
  )

  async function handleSave() {
    if (pending === null) return
    const sent = pending
    setSaving(true)
    setSaveError(null)
    try {
      const saved = await putCanvas(sessionId, version, sent.document)
      setVersion(saved)
      // Edits made while the request ran stay pending.
      setPending((current) => (current === sent ? null : current))
    } catch (error) {
      setSaveError(
        error instanceof ApiError
          ? error.message
          : 'The canvas could not be saved.',
      )
    } finally {
      setSaving(false)
    }
  }

  let body
  if (load.kind === 'loading') {
    body = <p>Loading the canvas…</p>
  } else if (load.kind === 'failed') {
    body = (
      <div className="error" role="alert">
        <p>The canvas could not be loaded.</p>
        <button
          type="button"
          onClick={() => {
            setLoad({ kind: 'loading' })
            setAttempt((n) => n + 1)
          }}
        >
          Load the canvas again
        </button>
      </div>
    )
  } else {
    body = (
      <CanvasEditor
        // A new session (or a reload) mounts a fresh editor: it reads
        // `initial` only when it mounts.
        key={`${sessionId}:${String(attempt)}`}
        initial={load.initial}
        readOnly={readOnly}
        onChange={handleChange}
      />
    )
  }

  const problems = pending?.issues.length ?? 0
  return (
    <section className="canvas-panel" aria-label="Design canvas">
      <div className="canvas-header">
        <h2>Design</h2>
        {load.kind === 'ready' &&
          (readOnly ? (
            <p className="hint">
              The interview has ended: the canvas is read-only.
            </p>
          ) : (
            <div className="canvas-save">
              <p className="hint" role="status">
                {saving
                  ? 'Saving…'
                  : pending === null
                    ? 'All changes saved.'
                    : problems > 0
                      ? problemCount(problems)
                      : 'Unsaved changes.'}
              </p>
              <button
                type="button"
                disabled={saving || pending === null || problems > 0}
                onClick={() => void handleSave()}
              >
                Save
              </button>
            </div>
          ))}
      </div>
      {saveError !== null && (
        <div className="error" role="alert">
          <p>{saveError}</p>
        </div>
      )}
      {body}
    </section>
  )
}
