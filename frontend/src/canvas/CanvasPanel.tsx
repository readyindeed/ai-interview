// The canvas next to the chat: the editor, the save status and the banners.
//
// Loading and saving belong to `useCanvasAutosave` (called in App, so the chat
// can flush before a turn). This component only shows what the hook reports
// and passes the candidate's choices back:
//
// * the status: Saved, Saving, Unsaved, Retrying, Conflict, Invalid (D9);
// * a conflict (412): "Load latest" or "Overwrite";
// * a refusal (422, 413, ...): what was refused, next to the affected node or
//   edge; it saves again after the next edit.

import type { SaverSnapshot, SaveStatus } from './autosave'
import CanvasEditor from './CanvasEditor'
import type { CanvasAutosave } from './useCanvasAutosave'
import type { CanvasIssue } from './validation'

interface Props {
  autosave: CanvasAutosave
  /** True unless the session is active or paused (or its state is unknown). */
  readOnly: boolean
}

const STATUS_TEXT: Record<SaveStatus, string> = {
  saved: 'Saved',
  saving: 'Saving',
  unsaved: 'Unsaved',
  retrying: 'Retrying',
  conflict: 'Conflict',
  invalid: 'Invalid',
}

const NO_ISSUES: CanvasIssue[] = []

function problemCount(count: number): string {
  return `Fix ${String(count)} ${count === 1 ? 'problem' : 'problems'} to save the canvas.`
}

/** A server issue as one line: where it is, then the fixed message. */
function issueLine(issue: CanvasIssue): string {
  const where =
    issue.elementId === null
      ? 'Canvas'
      : issue.field === ''
        ? issue.elementId
        : `${issue.elementId} ${issue.field}`
  return `${where}: ${issue.message}`
}

/** The banner under the header for the current status, if it needs one. */
function StatusDetail({
  snapshot,
  autosave,
}: {
  snapshot: SaverSnapshot
  autosave: CanvasAutosave
}) {
  const { problem } = snapshot
  if (snapshot.status === 'conflict') {
    return (
      <div className="error canvas-banner" role="alert">
        <p>
          The canvas was changed somewhere else, for example in another tab.
          Your changes are kept here but not saved.
        </p>
        {autosave.loadLatestFailed && (
          <p>The latest canvas could not be loaded. Try again.</p>
        )}
        <div className="canvas-banner-actions">
          <button type="button" onClick={autosave.loadLatest}>
            Load latest
          </button>
          <button
            type="button"
            disabled={snapshot.conflictVersion === null}
            onClick={autosave.overwrite}
          >
            Overwrite
          </button>
        </div>
        <p className="hint">
          Load latest replaces your changes with the saved canvas. Overwrite
          replaces the saved canvas with yours.
        </p>
      </div>
    )
  }
  if (snapshot.status === 'retrying') {
    return (
      <p className="hint">
        The canvas could not be saved. Trying again automatically.
      </p>
    )
  }
  if (problem?.kind === 'local') {
    return <p className="hint">{problemCount(problem.count)}</p>
  }
  if (problem?.kind === 'server') {
    return (
      <div className="error canvas-banner" role="alert">
        <p>
          The server refused the canvas. Fix the marked problems; it saves again
          after your next edit.
        </p>
        <ul className="field-issues">
          {problem.issues.map((issue, index) => (
            <li key={`${String(index)}:${issue.code}`}>{issueLine(issue)}</li>
          ))}
        </ul>
      </div>
    )
  }
  if (problem?.kind === 'too_large') {
    return (
      <div className="error canvas-banner" role="alert">
        <p>
          The canvas is too large to save. Remove something; it saves again
          after your next edit.
        </p>
      </div>
    )
  }
  if (problem?.kind === 'rejected') {
    return (
      <div className="error canvas-banner" role="alert">
        <p>The canvas could not be saved: {problem.message}</p>
      </div>
    )
  }
  return null
}

export default function CanvasPanel({ autosave, readOnly }: Props) {
  const { load, snapshot } = autosave
  // 409 `session_completed` on a save locks the editor even before the chat
  // learns that the session ended.
  const locked = readOnly || snapshot?.completed === true

  let body
  if (load.kind === 'idle' || load.kind === 'loading') {
    body = <p>Loading the canvas…</p>
  } else if (load.kind === 'failed') {
    body = (
      <div className="error" role="alert">
        <p>The canvas could not be loaded.</p>
        <button type="button" onClick={autosave.retryLoad}>
          Load the canvas again
        </button>
      </div>
    )
  } else {
    body = (
      <CanvasEditor
        // A new key mounts a fresh editor: it reads `initial` only when it
        // mounts (a reload, or "Load latest").
        key={load.editorKey}
        initial={load.initial}
        readOnly={locked}
        serverIssues={
          snapshot?.problem?.kind === 'server'
            ? snapshot.problem.issues
            : NO_ISSUES
        }
        onChange={autosave.edit}
      />
    )
  }

  return (
    <section className="canvas-panel" aria-label="Design canvas">
      <div className="canvas-header">
        <h2>Design</h2>
        {load.kind === 'ready' &&
          snapshot !== null &&
          (locked ? (
            <p className="hint">
              The interview has ended: the canvas is read-only.
            </p>
          ) : (
            <p
              className={`canvas-status status-${snapshot.status}`}
              role="status"
              data-testid="canvas-status"
            >
              {STATUS_TEXT[snapshot.status]}
            </p>
          ))}
      </div>
      {load.kind === 'ready' && snapshot !== null && !locked && (
        <StatusDetail snapshot={snapshot} autosave={autosave} />
      )}
      {body}
    </section>
  )
}
