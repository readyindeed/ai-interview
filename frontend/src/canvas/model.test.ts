import { describe, expect, it } from 'vitest'
import {
  type CanvasDocument,
  type ComponentNode,
  type ConnectionEdge,
  fromCanvas,
  toCanvas,
} from './model'

const DOCUMENT: CanvasDocument = {
  semantic_graph: {
    schema_version: 1,
    nodes: [
      { id: 'n1', type: 'client', label: 'Browser' },
      {
        id: 'n2',
        type: 'database',
        label: 'Users DB',
        description: 'Primary store.\nReplicated.',
        attributes: { engine: 'postgres', replicas: '2' },
      },
    ],
    edges: [
      {
        id: 'e1',
        source: 'n1',
        target: 'n2',
        kind: 'data_flow',
        label: 'reads',
      },
      { id: 'e2', source: 'n2', target: 'n1', kind: 'replication' },
    ],
  },
  layout: {
    nodes: {
      n1: { x: 0, y: -10.5 },
      n2: { x: 240, y: 80, w: 160, h: 60 },
    },
    edges: {},
  },
}

describe('fromCanvas / toCanvas', () => {
  it('round-trips a document unchanged', () => {
    const { nodes, edges } = fromCanvas(DOCUMENT)
    expect(toCanvas(nodes, edges)).toEqual(DOCUMENT)
  })

  it('maps graph and layout onto React Flow nodes and edges', () => {
    const { nodes, edges } = fromCanvas(DOCUMENT)
    expect(nodes[1]).toMatchObject({
      id: 'n2',
      type: 'component',
      position: { x: 240, y: 80 },
      width: 160,
      height: 60,
      data: {
        type: 'database',
        label: 'Users DB',
        description: 'Primary store.\nReplicated.',
        attributes: [
          { key: 'engine', value: 'postgres' },
          { key: 'replicas', value: '2' },
        ],
      },
    })
    expect(edges[0]).toMatchObject({
      id: 'e1',
      type: 'connection',
      source: 'n1',
      target: 'n2',
      data: { kind: 'data_flow', label: 'reads' },
    })
    expect(edges[1]?.data).toEqual({ kind: 'replication', label: '' })
  })

  it('places a node that has no layout entry instead of failing', () => {
    const { nodes } = fromCanvas({
      semantic_graph: {
        schema_version: 1,
        nodes: [{ id: 'n4', type: 'cache', label: 'Redis' }],
        edges: [],
      },
      layout: { nodes: {}, edges: {} },
    })
    expect(Number.isFinite(nodes[0]?.position.x)).toBe(true)
    expect(Number.isFinite(nodes[0]?.position.y)).toBe(true)
  })

  it('never saves the viewport or React Flow internal fields (D6)', () => {
    const { nodes, edges } = fromCanvas(DOCUMENT)
    // What React Flow adds while the editor runs.
    const live: ComponentNode[] = nodes.map((node) => ({
      ...node,
      selected: true,
      dragging: false,
      measured: { width: 150, height: 40 },
      zIndex: 3,
    }))
    const liveEdges: ConnectionEdge[] = edges.map((edge) => ({
      ...edge,
      selected: true,
      animated: false,
    }))

    const saved = toCanvas(live, liveEdges)

    expect(saved).toEqual(DOCUMENT)
    const json = JSON.stringify(saved)
    for (const key of [
      'viewport',
      'zoom',
      'measured',
      'selected',
      'dragging',
      'zIndex',
      'position',
      'data',
    ]) {
      expect(json).not.toContain(`"${key}"`)
    }
    expect(Object.keys(saved)).toEqual(['semantic_graph', 'layout'])
  })

  it('leaves empty optional text out instead of sending ""', () => {
    const { nodes, edges } = fromCanvas(DOCUMENT)
    const cleared = nodes.map((node) => ({
      ...node,
      data: { ...node.data, description: '', attributes: [] },
    }))
    const clearedEdges = edges.map((edge) => ({
      ...edge,
      data: { kind: 'data_flow' as const, label: '' },
    }))

    const saved = toCanvas(cleared, clearedEdges)

    expect(saved.semantic_graph.nodes[1]).toEqual({
      id: 'n2',
      type: 'database',
      label: 'Users DB',
    })
    expect(saved.semantic_graph.edges[0]).toEqual({
      id: 'e1',
      source: 'n1',
      target: 'n2',
      kind: 'data_flow',
    })
  })

  it('saves no size for a node the candidate never sized', () => {
    const { nodes } = fromCanvas(DOCUMENT)
    expect(toCanvas(nodes, []).layout.nodes.n1).toEqual({ x: 0, y: -10.5 })
  })
})
