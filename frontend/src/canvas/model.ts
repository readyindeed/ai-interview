// The canvas document and its React Flow form (M04 D4, D5, D6).
//
// The backend stores two JSON documents: `semantic_graph` (what the AI may
// read) and `layout` (positions, UI only). React Flow wants one list of nodes
// with positions and one list of edges. `fromCanvas` and `toCanvas` convert
// between the two, and they are the only place that knows both shapes.
//
// `toCanvas` copies only the fields listed in D5 and D6. Everything React Flow
// adds while the editor runs (`selected`, `dragging`, `measured`, `zIndex`,
// ...) and the viewport (pan and zoom) are never saved: the editor calls
// `fitView` on load instead (D6).

import type { Edge, Node } from '@xyflow/react'

export const NODE_TYPES = [
  'client',
  'cdn',
  'load_balancer',
  'api_gateway',
  'service',
  'worker',
  'cache',
  'database',
  'object_storage',
  'message_queue',
  'search_index',
  'external_service',
  'other',
] as const
export type NodeType = (typeof NODE_TYPES)[number]

export const EDGE_KINDS = [
  'sync_request',
  'async_message',
  'data_flow',
  'replication',
] as const
export type EdgeKind = (typeof EDGE_KINDS)[number]

export const NODE_TYPE_LABELS: Record<NodeType, string> = {
  client: 'Client',
  cdn: 'CDN',
  load_balancer: 'Load balancer',
  api_gateway: 'API gateway',
  service: 'Service',
  worker: 'Worker',
  cache: 'Cache',
  database: 'Database',
  object_storage: 'Object storage',
  message_queue: 'Message queue',
  search_index: 'Search index',
  external_service: 'External service',
  other: 'Other',
}

export const EDGE_KIND_LABELS: Record<EdgeKind, string> = {
  sync_request: 'Sync request',
  async_message: 'Async message',
  data_flow: 'Data flow',
  replication: 'Replication',
}

// --- The saved document (the API body) ------------------------------------

export interface GraphNode {
  id: string
  type: NodeType
  label: string
  description?: string
  attributes?: Record<string, string>
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  kind: EdgeKind
  label?: string
}

export interface SemanticGraph {
  schema_version: 1
  nodes: GraphNode[]
  edges: GraphEdge[]
}

export interface NodeLayout {
  x: number
  y: number
  w?: number
  h?: number
}

export interface CanvasLayout {
  nodes: Record<string, NodeLayout>
  edges: Record<string, { source_handle?: string; target_handle?: string }>
}

export interface CanvasDocument {
  semantic_graph: SemanticGraph
  layout: CanvasLayout
}

// --- The editor form (React Flow) ------------------------------------------

export interface Attribute {
  key: string
  value: string
}

// `type`, not `interface`: React Flow requires node data to be assignable to
// `Record<string, unknown>`, and only type aliases get that implicit index
// signature in TypeScript.
//
// Optional text is an empty string here, so the inputs are always
// controlled; `toCanvas` leaves it out of the document. Attributes are a list
// while editing, so a half-typed or duplicate key is still visible (the
// checks in validation.ts report it).
// eslint-disable-next-line @typescript-eslint/consistent-type-definitions -- see above
export type ComponentData = {
  type: NodeType
  label: string
  description: string
  attributes: Attribute[]
}
export type ComponentNode = Node<ComponentData, 'component'>

// eslint-disable-next-line @typescript-eslint/consistent-type-definitions -- see above
export type ConnectionData = {
  kind: EdgeKind
  label: string
}
export type ConnectionEdge = Edge<ConnectionData, 'connection'>

/** Where a node without a layout entry goes: a simple grid (D6 allows it). */
function autoPosition(index: number): { x: number; y: number } {
  return { x: (index % 5) * 220, y: Math.floor(index / 5) * 140 }
}

export function fromCanvas(document: CanvasDocument): {
  nodes: ComponentNode[]
  edges: ConnectionEdge[]
} {
  const { semantic_graph: graph, layout } = document
  const nodes = graph.nodes.map((node, index): ComponentNode => {
    // A missing entry is allowed (D6). `Object.hasOwn` makes that visible
    // to TypeScript, which types a plain index as always present.
    const placed = Object.hasOwn(layout.nodes, node.id)
      ? layout.nodes[node.id]
      : undefined
    const result: ComponentNode = {
      id: node.id,
      type: 'component',
      position: placed ? { x: placed.x, y: placed.y } : autoPosition(index),
      data: {
        type: node.type,
        label: node.label,
        description: node.description ?? '',
        attributes: Object.entries(node.attributes ?? {}).map(
          ([key, value]) => ({ key, value }),
        ),
      },
    }
    // A stored size is kept as a fixed size. The editor itself never sets one
    // (it has no resize handle), so new nodes save none.
    if (placed?.w !== undefined) result.width = placed.w
    if (placed?.h !== undefined) result.height = placed.h
    return result
  })
  // Edge handles in `layout.edges` are not used: every node has exactly one
  // unnamed source and one unnamed target handle, so the editor writes none.
  // A handle ID the nodes do not have would stop React Flow drawing the edge.
  const edges = graph.edges.map((edge): ConnectionEdge => ({
    id: edge.id,
    type: 'connection',
    source: edge.source,
    target: edge.target,
    data: { kind: edge.kind, label: edge.label ?? '' },
  }))
  return { nodes, edges }
}

export function toCanvas(
  nodes: readonly ComponentNode[],
  edges: readonly ConnectionEdge[],
): CanvasDocument {
  const layoutNodes: Record<string, NodeLayout> = {}
  const graphNodes = nodes.map((node): GraphNode => {
    const placed: NodeLayout = { x: node.position.x, y: node.position.y }
    if (node.width !== undefined) placed.w = node.width
    if (node.height !== undefined) placed.h = node.height
    layoutNodes[node.id] = placed

    const { type, label, description, attributes } = node.data
    const result: GraphNode = { id: node.id, type, label }
    if (description !== '') result.description = description
    if (attributes.length > 0) {
      result.attributes = Object.fromEntries(
        attributes.map(({ key, value }) => [key, value]),
      )
    }
    return result
  })
  const graphEdges = edges.map((edge): GraphEdge => {
    const kind = edge.data?.kind ?? 'sync_request'
    const label = edge.data?.label ?? ''
    const result: GraphEdge = {
      id: edge.id,
      source: edge.source,
      target: edge.target,
      kind,
    }
    if (label !== '') result.label = label
    return result
  })
  return {
    semantic_graph: { schema_version: 1, nodes: graphNodes, edges: graphEdges },
    layout: { nodes: layoutNodes, edges: {} },
  }
}
