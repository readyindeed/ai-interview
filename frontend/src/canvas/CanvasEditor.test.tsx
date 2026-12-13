import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { createElement } from 'react'
import type { Connection } from '@xyflow/react'
import { beforeAll, describe, expect, it, vi } from 'vitest'
import CanvasEditor from './CanvasEditor'
import { type CanvasDocument, NODE_TYPE_LABELS, NODE_TYPES } from './model'
import type { CanvasIssue } from './validation'
import { installReactFlowJsdom } from './testing/reactFlowJsdom'
import { expectInert, HOSTILE_LABEL } from '../test/hostileContent'

// jsdom cannot drag a connection line: React Flow finds the target handle
// with pointer positions and `elementFromPoint`, which jsdom does not lay out.
// So the real ReactFlow renders, but its props are captured, and the
// "connect" test calls the editor's own `onConnect` and `isValidConnection`
// handlers the way React Flow would. Dragging a real connection is covered by
// the browser test (frontend/e2e/canvas.spec.ts).
const flow = vi.hoisted(() => ({
  props: null as Record<string, unknown> | null,
}))
vi.mock('@xyflow/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@xyflow/react')>()
  function CapturingReactFlow(props: Record<string, unknown>) {
    flow.props = props
    return createElement(actual.ReactFlow, props)
  }
  return { ...actual, ReactFlow: CapturingReactFlow }
})

beforeAll(() => {
  installReactFlowJsdom()
})

const EMPTY: CanvasDocument = {
  semantic_graph: { schema_version: 1, nodes: [], edges: [] },
  layout: { nodes: {}, edges: {} },
}

const TWO_NODES: CanvasDocument = {
  semantic_graph: {
    schema_version: 1,
    nodes: [
      { id: 'n1', type: 'client', label: 'Browser' },
      { id: 'n2', type: 'service', label: 'API' },
      { id: 'n3', type: 'database', label: 'Users DB' },
    ],
    edges: [
      { id: 'e1', source: 'n1', target: 'n2', kind: 'sync_request' },
      { id: 'e2', source: 'n2', target: 'n3', kind: 'data_flow' },
    ],
  },
  layout: {
    nodes: { n1: { x: 0, y: 0 }, n2: { x: 200, y: 0 }, n3: { x: 400, y: 0 } },
    edges: {},
  },
}

type OnChange = (document: CanvasDocument, issues: CanvasIssue[]) => void

function renderEditor(initial: CanvasDocument, readOnly = false) {
  const onChange = vi.fn<OnChange>()
  render(
    <CanvasEditor initial={initial} readOnly={readOnly} onChange={onChange} />,
  )
  const last = () => {
    const call = onChange.mock.lastCall
    if (call === undefined) throw new Error('onChange was not called')
    return { document: call[0], issues: call[1] }
  }
  return { onChange, last }
}

function connect(connection: Connection): boolean {
  const props = flow.props
  if (props === null) throw new Error('ReactFlow did not render')
  const isValid = props.isValidConnection as (c: Connection) => boolean
  const onConnect = props.onConnect as (c: Connection) => void
  const valid = isValid(connection)
  if (valid) {
    act(() => {
      onConnect(connection)
    })
  }
  return valid
}

function selectNode(id: string) {
  fireEvent.click(screen.getByTestId(`rf__node-${id}`))
}

const inspector = () => screen.getByRole('complementary', { name: 'Inspector' })

describe('CanvasEditor', () => {
  it('renders hostile node and edge labels as plain text (REA-99)', () => {
    const hostile: CanvasDocument = {
      semantic_graph: {
        schema_version: 1,
        nodes: [
          { id: 'n1', type: 'client', label: HOSTILE_LABEL },
          { id: 'n2', type: 'service', label: 'API' },
        ],
        edges: [
          {
            id: 'e1',
            source: 'n1',
            target: 'n2',
            kind: 'sync_request',
            label: HOSTILE_LABEL,
          },
        ],
      },
      layout: {
        nodes: { n1: { x: 0, y: 0 }, n2: { x: 200, y: 0 } },
        edges: {},
      },
    }
    const { container } = render(
      <CanvasEditor initial={hostile} readOnly={false} onChange={vi.fn()} />,
    )
    const node = container.querySelector('.component-label')
    expect(node?.textContent).toBe(HOSTILE_LABEL)
    expectInert(container)
  })

  it('adds one node of each D4 type from the palette', () => {
    const { last } = renderEditor(EMPTY)
    const palette = screen.getByRole('group', { name: 'Add component' })

    for (const type of NODE_TYPES) {
      fireEvent.click(
        within(palette).getByRole('button', { name: NODE_TYPE_LABELS[type] }),
      )
    }

    const { nodes } = last().document.semantic_graph
    expect(nodes.map((node) => node.type)).toEqual([...NODE_TYPES])
    expect(nodes.map((node) => node.id)).toEqual(
      NODE_TYPES.map((_, i) => `n${String(i + 1)}`),
    )
    // The default label is the type's name, so a new node is valid at once.
    expect(nodes[2]?.label).toBe('Load balancer')
    expect(last().issues).toEqual([])
    // Every node is placed and rendered.
    expect(Object.keys(last().document.layout.nodes)).toHaveLength(13)
    expect(screen.getByTestId('rf__node-n13').textContent).toContain('Other')
  })

  it('connects two nodes as a directed sync_request edge with the next ID', () => {
    const { last } = renderEditor(TWO_NODES)

    expect(
      connect({
        source: 'n1',
        target: 'n3',
        sourceHandle: null,
        targetHandle: null,
      }),
    ).toBe(true)

    expect(last().document.semantic_graph.edges).toContainEqual({
      id: 'e3',
      source: 'n1',
      target: 'n3',
      kind: 'sync_request',
    })
  })

  it('refuses a self-loop and a duplicate connection (D5)', () => {
    renderEditor(TWO_NODES)
    expect(
      connect({
        source: 'n1',
        target: 'n1',
        sourceHandle: null,
        targetHandle: null,
      }),
    ).toBe(false)
    // n1 -> n2 already exists as sync_request.
    expect(
      connect({
        source: 'n1',
        target: 'n2',
        sourceHandle: null,
        targetHandle: null,
      }),
    ).toBe(false)
    // The opposite direction is a different edge.
    expect(
      connect({
        source: 'n2',
        target: 'n1',
        sourceHandle: null,
        targetHandle: null,
      }),
    ).toBe(true)
  })

  it('edits the label of the selected node, rendered as plain text', () => {
    const { last } = renderEditor(TWO_NODES)
    selectNode('n1')

    const label = within(inspector()).getByRole('textbox', { name: 'Label' })
    expect((label as HTMLInputElement).value).toBe('Browser')
    fireEvent.change(label, { target: { value: '<b>Mobile</b> app' } })

    expect(last().document.semantic_graph.nodes[0]?.label).toBe(
      '<b>Mobile</b> app',
    )
    const node = screen.getByTestId('rf__node-n1')
    expect(node.textContent).toContain('<b>Mobile</b> app')
    expect(node.querySelector('b')).toBeNull()
  })

  it('shows an empty label as a problem next to the field', () => {
    const { last } = renderEditor(TWO_NODES)
    selectNode('n1')
    fireEvent.change(
      within(inspector()).getByRole('textbox', { name: 'Label' }),
      { target: { value: '' } },
    )
    expect(last().issues).toEqual([
      expect.objectContaining({
        elementId: 'n1',
        field: 'label',
        code: 'required',
      }),
    ])
    expect(within(inspector()).getByText('Required.')).toBeDefined()
  })

  it('edits the description of the selected node', () => {
    const { last } = renderEditor(TWO_NODES)
    selectNode('n3')
    fireEvent.change(
      within(inspector()).getByRole('textbox', { name: 'Description' }),
      { target: { value: 'Primary.\nReplicated.' } },
    )
    expect(last().document.semantic_graph.nodes[2]?.description).toBe(
      'Primary.\nReplicated.',
    )
  })

  it('adds and removes an attribute', () => {
    const { last } = renderEditor(TWO_NODES)
    selectNode('n3')
    const panel = inspector()

    fireEvent.click(
      within(panel).getByRole('button', { name: 'Add attribute' }),
    )
    fireEvent.change(
      within(panel).getByRole('textbox', { name: 'Attribute 1 key' }),
      { target: { value: 'engine' } },
    )
    fireEvent.change(
      within(panel).getByRole('textbox', { name: 'Attribute 1 value' }),
      { target: { value: 'postgres' } },
    )
    expect(last().document.semantic_graph.nodes[2]?.attributes).toEqual({
      engine: 'postgres',
    })

    fireEvent.click(
      within(panel).getByRole('button', { name: 'Remove attribute 1' }),
    )
    expect(last().document.semantic_graph.nodes[2]).not.toHaveProperty(
      'attributes',
    )
    expect(
      within(panel).queryByRole('textbox', { name: 'Attribute 1 key' }),
    ).toBeNull()
  })

  it('allows at most 8 attributes', () => {
    renderEditor(TWO_NODES)
    selectNode('n3')
    const add = within(inspector()).getByRole('button', {
      name: 'Add attribute',
    })
    for (let i = 0; i < 8; i += 1) fireEvent.click(add)
    expect(add.hasAttribute('disabled')).toBe(true)
  })

  it('keyboard delete removes the selected node and its edges', async () => {
    const { onChange, last } = renderEditor(TWO_NODES)
    selectNode('n2')

    fireEvent.keyDown(document, { key: 'Delete', code: 'Delete' })

    // React Flow deletes asynchronously (`deleteElements` returns a promise).
    await waitFor(() => {
      expect(onChange).toHaveBeenCalled()
    })
    const graph = last().document.semantic_graph
    expect(graph.nodes.map((node) => node.id)).toEqual(['n1', 'n3'])
    // e1 (n1 -> n2) and e2 (n2 -> n3) both touched n2.
    expect(graph.edges).toEqual([])
    expect(last().document.layout.nodes).not.toHaveProperty('n2')
    expect(screen.queryByTestId('rf__node-n2')).toBeNull()
  })

  it('edits the kind and label of the selected edge', () => {
    const { last } = renderEditor(TWO_NODES)
    fireEvent.click(screen.getByTestId('rf__edge-e1'))
    const panel = inspector()

    fireEvent.change(within(panel).getByRole('combobox', { name: 'Kind' }), {
      target: { value: 'async_message' },
    })
    fireEvent.change(within(panel).getByRole('textbox', { name: 'Label' }), {
      target: { value: 'enqueue' },
    })

    expect(last().document.semantic_graph.edges[0]).toEqual({
      id: 'e1',
      source: 'n1',
      target: 'n2',
      kind: 'async_message',
      label: 'enqueue',
    })
  })

  it('never puts the viewport into the document', () => {
    const { last } = renderEditor(TWO_NODES)
    selectNode('n1')
    fireEvent.change(
      within(inspector()).getByRole('textbox', { name: 'Label' }),
      { target: { value: 'Web' } },
    )
    expect(Object.keys(last().document)).toEqual(['semantic_graph', 'layout'])
    expect(JSON.stringify(last().document)).not.toMatch(
      /viewport|zoom|selected|measured/,
    )
  })

  it('keeps the React Flow attribution visible', () => {
    renderEditor(EMPTY)
    const link = document.querySelector('.react-flow__attribution a')
    expect(link?.getAttribute('href')).toMatch(/^https:\/\/reactflow\.dev/)
  })

  describe('read-only (Completed session)', () => {
    it('has no palette, no usable handles and no inspector inputs', () => {
      renderEditor(TWO_NODES, true)

      expect(screen.queryByRole('group', { name: 'Add component' })).toBeNull()
      expect(
        document.querySelectorAll('.react-flow__handle.connectable'),
      ).toHaveLength(0)
      for (const handle of document.querySelectorAll('.react-flow__handle')) {
        expect(handle.classList.contains('handle-hidden')).toBe(true)
      }

      selectNode('n1')
      const panel = inspector()
      expect(panel.textContent).toContain('Browser')
      expect(within(panel).queryAllByRole('textbox')).toEqual([])
      expect(within(panel).queryAllByRole('combobox')).toEqual([])
      expect(within(panel).queryAllByRole('button')).toEqual([])
    })

    it('ignores keyboard delete and refuses connections', async () => {
      const { onChange } = renderEditor(TWO_NODES, true)
      selectNode('n2')
      fireEvent.keyDown(document, { key: 'Delete', code: 'Delete' })
      // Give an (unwanted) asynchronous delete the time it would need.
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)))
      expect(screen.getByTestId('rf__node-n2')).toBeDefined()
      expect(
        connect({
          source: 'n1',
          target: 'n3',
          sourceHandle: null,
          targetHandle: null,
        }),
      ).toBe(false)
      expect(onChange).not.toHaveBeenCalled()
    })
  })
})
