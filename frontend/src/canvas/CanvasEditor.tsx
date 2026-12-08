// The candidate's design canvas (M04 T05).
//
// React Flow owns drawing, dragging, zooming and connecting. This component
// owns the rules around it:
//
// * the palette adds typed nodes at the centre of the visible area;
// * connections are directed `sync_request` edges by default, never a
//   self-loop or a duplicate (D5);
// * the Inspector edits the selected element;
// * every change to the saved content is reported through `onChange`, with
//   the client-side issues (validation.ts).
//
// It makes no network call: loading and saving belong to the autosave hook
// (useCanvasAutosave.ts). Only the candidate edits the graph; the editor
// applies no graph from anywhere but its `initial` prop. `serverIssues` (a
// refused save, 422) are only shown, next to the fields and as marked nodes
// and edges; they are not reported back through `onChange`.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type EdgeTypes,
  type NodeTypes,
} from '@xyflow/react'
import { ComponentNodeView, ConnectionEdgeView } from './FlowElements'
import { nextId } from './ids'
import Inspector from './Inspector'
import {
  type CanvasDocument,
  type ComponentData,
  type ComponentNode,
  type ConnectionData,
  type ConnectionEdge,
  fromCanvas,
  NODE_TYPE_LABELS,
  type NodeType,
  toCanvas,
} from './model'
import Palette from './Palette'
import { IssueIdsContext, ReadOnlyContext } from './readOnlyContext'
import {
  type CanvasIssue,
  checkCanvas,
  MAX_EDGES,
  MAX_NODES,
} from './validation'

interface Props {
  /** The loaded document. Read once, when the editor mounts. */
  initial: CanvasDocument
  readOnly: boolean
  /** Problems the server found in the last save (422), shown with the local ones. */
  serverIssues?: readonly CanvasIssue[]
  /** Called after each change to the saved content, not for selection or zoom. */
  onChange?: (document: CanvasDocument, issues: CanvasIssue[]) => void
}

// Defined once, outside the component: React Flow warns (and re-mounts every
// node) when these objects change identity between renders.
const NODE_TYPES_MAP: NodeTypes = { component: ComponentNodeView }
const EDGE_TYPES_MAP: EdgeTypes = { connection: ConnectionEdgeView }
const ARROW = { type: MarkerType.ArrowClosed } as const
const DELETE_KEYS = ['Backspace', 'Delete']
// A small graph would otherwise open at zoom 2 (T02 spike finding 4).
const FIT_VIEW_OPTIONS = { maxZoom: 1 }
// About half a node, so a new node's centre lands at the viewport centre.
const HALF_NODE = { x: 80, y: 20 }
const NO_ISSUES: readonly CanvasIssue[] = []

/** The arrow is display only: it is not part of the saved document. */
function withArrow(edge: ConnectionEdge): ConnectionEdge {
  return { ...edge, markerEnd: ARROW }
}

function isDuplicate(
  edges: readonly ConnectionEdge[],
  connection: Connection,
): boolean {
  return edges.some(
    (edge) =>
      edge.source === connection.source &&
      edge.target === connection.target &&
      (edge.data?.kind ?? 'sync_request') === 'sync_request',
  )
}

export default function CanvasEditor(props: Props) {
  const serverIssues = props.serverIssues ?? NO_ISSUES
  const refusedIds = useMemo(
    () =>
      new Set(
        serverIssues.flatMap((issue) =>
          issue.elementId === null ? [] : [issue.elementId],
        ),
      ),
    [serverIssues],
  )
  // `useReactFlow` (used below for the viewport centre) needs a provider
  // above the component that calls it.
  return (
    <ReactFlowProvider>
      <ReadOnlyContext value={props.readOnly}>
        <IssueIdsContext value={refusedIds}>
          <Editor {...props} serverIssues={serverIssues} />
        </IssueIdsContext>
      </ReadOnlyContext>
    </ReactFlowProvider>
  )
}

function Editor({
  initial,
  readOnly,
  serverIssues = NO_ISSUES,
  onChange,
}: Props) {
  // A function initialiser runs on the first render only, so `initial` is
  // converted (and read) once, when the editor mounts.
  const [loaded] = useState(() => fromCanvas(initial))
  const [nodes, setNodes, onNodesChange] = useNodesState<ComponentNode>(
    loaded.nodes,
  )
  const [edges, setEdges, onEdgesChange] = useEdgesState<ConnectionEdge>(
    loaded.edges.map(withArrow),
  )
  const { screenToFlowPosition } = useReactFlow()
  const flowRef = useRef<HTMLDivElement>(null)

  const issues = useMemo(() => checkCanvas(nodes, edges), [nodes, edges])

  // Report the saved content when it changed. Selecting, measuring or zooming
  // changes React Flow state but not the document, so the JSON comparison
  // filters them out. While a node is being dragged, nothing is reported:
  // the position counts once the drag stops.
  const lastSaved = useRef<string | null>(null)
  useEffect(() => {
    if (nodes.some((node) => node.dragging === true)) return
    const document = toCanvas(nodes, edges)
    const json = JSON.stringify(document)
    if (lastSaved.current === null) {
      lastSaved.current = json // The loaded state is not a change.
      return
    }
    if (json === lastSaved.current) return
    lastSaved.current = json
    onChange?.(document, issues)
  }, [nodes, edges, issues, onChange])

  const addNode = useCallback(
    (type: NodeType) => {
      const box = flowRef.current?.getBoundingClientRect()
      const centre = screenToFlowPosition({
        x: box ? box.left + box.width / 2 : 0,
        y: box ? box.top + box.height / 2 : 0,
      })
      setNodes((current) => {
        const id = nextId('n', current)
        if (id === null || current.length >= MAX_NODES) return current
        // Successive nodes are offset a little so they do not stack exactly.
        const shift = (current.length % 6) * 16
        const node: ComponentNode = {
          id,
          type: 'component',
          position: {
            x: centre.x - HALF_NODE.x + shift,
            y: centre.y - HALF_NODE.y + shift,
          },
          data: {
            type,
            label: NODE_TYPE_LABELS[type],
            description: '',
            attributes: [],
          },
          // Select the new node so the Inspector opens on it.
          selected: true,
        }
        return [
          ...current.map((other) =>
            other.selected === true ? { ...other, selected: false } : other,
          ),
          node,
        ]
      })
      setEdges((current) =>
        current.map((edge) =>
          edge.selected === true ? { ...edge, selected: false } : edge,
        ),
      )
    },
    [screenToFlowPosition, setNodes, setEdges],
  )

  const isValidConnection = useCallback(
    (connection: Connection | ConnectionEdge) =>
      !readOnly &&
      connection.source !== connection.target &&
      edges.length < MAX_EDGES &&
      !isDuplicate(edges, connection as Connection),
    [readOnly, edges],
  )

  const onConnect = useCallback(
    (connection: Connection) => {
      setEdges((current) => {
        const id = nextId('e', current)
        if (
          id === null ||
          readOnly ||
          connection.source === connection.target ||
          current.length >= MAX_EDGES ||
          isDuplicate(current, connection)
        ) {
          return current
        }
        return [
          ...current,
          withArrow({
            id,
            type: 'connection',
            source: connection.source,
            target: connection.target,
            data: { kind: 'sync_request', label: '' },
          }),
        ]
      })
    },
    [readOnly, setEdges],
  )

  const updateNode = useCallback(
    (id: string, patch: Partial<ComponentData>) => {
      setNodes((current) =>
        current.map((node) =>
          node.id === id ? { ...node, data: { ...node.data, ...patch } } : node,
        ),
      )
    },
    [setNodes],
  )

  const updateEdge = useCallback(
    (id: string, patch: Partial<ConnectionData>) => {
      setEdges((current) =>
        current.map((edge) =>
          edge.id === id && edge.data
            ? { ...edge, data: { ...edge.data, ...patch } }
            : edge,
        ),
      )
    },
    [setEdges],
  )

  const selectedNode = nodes.find((node) => node.selected === true) ?? null
  const selectedEdge =
    selectedNode === null
      ? (edges.find((edge) => edge.selected === true) ?? null)
      : null
  const selectedId = selectedNode?.id ?? selectedEdge?.id ?? null
  // The Inspector and the list below show the local issues and the server's.
  // A server issue the local checks also found is shown once.
  const shown = [
    ...issues,
    ...serverIssues.filter(
      (server) =>
        !issues.some(
          (local) =>
            local.elementId === server.elementId &&
            local.field === server.field &&
            local.code === server.code,
        ),
    ),
  ]
  const selectedIssues = shown.filter((issue) => issue.elementId === selectedId)
  const canvasIssues = issues.filter((issue) => issue.elementId === null)

  return (
    <div className={readOnly ? 'canvas-editor read-only' : 'canvas-editor'}>
      {!readOnly && (
        <Palette canAdd={nodes.length < MAX_NODES} onAdd={addNode} />
      )}
      <div className="canvas-flow" ref={flowRef}>
        <ReactFlow<ComponentNode, ConnectionEdge>
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES_MAP}
          edgeTypes={EDGE_TYPES_MAP}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          isValidConnection={isValidConnection}
          nodesDraggable={!readOnly}
          nodesConnectable={!readOnly}
          edgesReconnectable={false}
          deleteKeyCode={readOnly ? null : DELETE_KEYS}
          fitView
          fitViewOptions={FIT_VIEW_OPTIONS}
        >
          <Background />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      {canvasIssues.length > 0 && (
        <ul className="field-issues">
          {canvasIssues.map((issue) => (
            <li key={issue.code}>{issue.message}</li>
          ))}
        </ul>
      )}
      <Inspector
        node={selectedNode}
        edge={selectedEdge}
        issues={selectedIssues}
        readOnly={readOnly}
        onNodeChange={updateNode}
        onEdgeChange={updateEdge}
      />
    </div>
  )
}
