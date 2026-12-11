import { useEffect, useState } from 'react'
import CanvasEditor from '../canvas/CanvasEditor'
import { type CanvasRevisionView, getCanvasRevision } from '../canvas/api'
import type { CanvasEvidence } from './api'

interface Props {
  sessionId: string
  evidence: CanvasEvidence
  onClose: () => void
}

/**
 * A frozen canvas revision, read-only (M06 A12). Built on `CanvasEditor` with
 * `readOnly`, not on `CanvasPanel`: that one edits the live draft and autosaves.
 * Nothing here writes. The cited nodes and edges are listed by label.
 */
export default function CanvasRevisionViewer({
  sessionId,
  evidence,
  onClose,
}: Props) {
  const [revision, setRevision] = useState<CanvasRevisionView | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let ignore = false
    getCanvasRevision(sessionId, evidence.revision_id).then(
      (loaded) => {
        if (!ignore) setRevision(loaded)
      },
      () => {
        if (!ignore) setError('The canvas revision could not be loaded.')
      },
    )
    return () => {
      ignore = true
    }
  }, [sessionId, evidence.revision_id])

  const titleId = `canvas-revision-${evidence.revision_id}`
  const graph = revision?.document.semantic_graph
  const cited = [
    ...(evidence.node_ids ?? []).map(
      (id) => graph?.nodes.find((n) => n.id === id)?.label ?? id,
    ),
    ...(evidence.edge_ids ?? []).map(
      (id) => graph?.edges.find((e) => e.id === id)?.label ?? id,
    ),
  ]

  return (
    <section className="canvas-revision" aria-labelledby={titleId}>
      <h2 id={titleId}>{`Canvas revision ${String(evidence.revision_no)}`}</h2>
      <button type="button" className="link" onClick={onClose}>
        Close canvas
      </button>
      {error !== null && <p role="alert">{error}</p>}
      {revision !== null && (
        <>
          {cited.length > 0 && <p>{`Cited: ${cited.join(', ')}`}</p>}
          <CanvasEditor initial={revision.document} readOnly />
        </>
      )}
    </section>
  )
}
