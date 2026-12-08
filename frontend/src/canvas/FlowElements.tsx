// The custom node and edge that React Flow renders for the canvas.
//
// Rendering safety: labels are React text children, so they are always text,
// never HTML or Markdown. Positions use React `style` props (CSSOM), which the
// production CSP allows; nothing here renders a <style> element (T02 spike).

import { useContext } from 'react'
import {
  BaseEdge,
  EdgeLabelRenderer,
  Handle,
  Position,
  getBezierPath,
  type EdgeProps,
  type NodeProps,
} from '@xyflow/react'
import { NODE_ICONS } from './icons'
import type { ComponentNode, ConnectionEdge } from './model'
import { IssueIdsContext, ReadOnlyContext } from './readOnlyContext'

export function ComponentNodeView({ id, data }: NodeProps<ComponentNode>) {
  const readOnly = useContext(ReadOnlyContext)
  const refused = useContext(IssueIdsContext).has(id)
  const NodeIcon = NODE_ICONS[data.type]
  // One unnamed target handle on the left and one unnamed source handle on
  // the right. Read-only nodes keep them, hidden and not connectable: React
  // Flow anchors edges to handles and draws no edge without them.
  const handleClass = readOnly ? 'handle-hidden' : undefined
  return (
    <div
      className={`component-node component-${data.type}${refused ? ' has-issue' : ''}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        isConnectable={!readOnly}
        className={handleClass}
      />
      <NodeIcon />
      <span className="component-label">{data.label}</span>
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={!readOnly}
        className={handleClass}
      />
    </div>
  )
}

export function ConnectionEdgeView({
  id,
  data,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  markerEnd,
}: EdgeProps<ConnectionEdge>) {
  const [path, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
  })
  const kind = data?.kind ?? 'sync_request'
  const label = data?.label ?? ''
  const refused = useContext(IssueIdsContext).has(id)
  return (
    <>
      <BaseEdge
        path={path}
        markerEnd={markerEnd}
        className={`edge-${kind}${refused ? ' has-issue' : ''}`}
      />
      {label !== '' && (
        <EdgeLabelRenderer>
          {/* Display only (edited in the Inspector), and it lets clicks pass
              through (`pointer-events: none` in index.css), so it never
              takes focus or selection from the edge. */}
          <div
            className="edge-label"
            style={{
              transform: `translate(-50%, -50%) translate(${String(labelX)}px, ${String(labelY)}px)`,
            }}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  )
}
