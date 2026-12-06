import { useState } from 'react'
import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  useReactFlow,
  type Edge,
  type EdgeProps,
} from '@xyflow/react'

export type LabelledEdgeType = Edge<{ label: string }, 'labelled'>

// A custom edge whose label is edited in place: double-click, type, Enter.
// The label is positioned with a React `style` prop (CSSOM), the pattern the
// real editor will use, so the spike exercises it under the CSP.
export function LabelledEdge({
  id,
  data,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  markerEnd,
}: EdgeProps<LabelledEdgeType>) {
  const { updateEdgeData } = useReactFlow()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [path, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
  })
  const label = data?.label ?? ''

  return (
    <>
      <BaseEdge path={path} markerEnd={markerEnd} />
      <EdgeLabelRenderer>
        {/* Portal events still bubble through the React tree to the edge,
            which would select and focus itself and blur the input. */}
        <div
          className="edge-label nodrag nopan"
          onClick={(event) => {
            event.stopPropagation()
          }}
          onDoubleClick={(event) => {
            event.stopPropagation()
          }}
          style={{ transform: `translate(-50%, -50%) translate(${String(labelX)}px, ${String(labelY)}px)` }}
        >
          {editing ? (
            <input
              aria-label="Edge label"
              value={draft}
              autoFocus
              onChange={(event) => {
                setDraft(event.target.value)
              }}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  updateEdgeData(id, { label: draft })
                  setEditing(false)
                } else if (event.key === 'Escape') {
                  setEditing(false)
                }
              }}
              onBlur={() => {
                setEditing(false)
              }}
            />
          ) : (
            <span
              data-testid={`edge-label-${id}`}
              onDoubleClick={() => {
                setDraft(label)
                setEditing(true)
              }}
            >
              {label}
            </span>
          )}
        </div>
      </EdgeLabelRenderer>
    </>
  )
}
