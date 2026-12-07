import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from 'vitest'
import CanvasPanel from './CanvasPanel'
import type { CanvasDocument } from './model'
import { installReactFlowJsdom } from './testing/reactFlowJsdom'

beforeAll(() => {
  installReactFlowJsdom()
})

const SESSION = '11111111-1111-4111-8111-111111111111'
const PATH = `/api/sessions/${SESSION}/canvas`

const STORED: CanvasDocument = {
  semantic_graph: {
    schema_version: 1,
    nodes: [
      { id: 'n1', type: 'client', label: 'Browser' },
      { id: 'n2', type: 'service', label: 'API' },
    ],
    edges: [{ id: 'e1', source: 'n1', target: 'n2', kind: 'sync_request' }],
  },
  layout: {
    nodes: { n1: { x: 10, y: 20 }, n2: { x: 310, y: 120 } },
    edges: {},
  },
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/**
 * A tiny in-memory canvas endpoint: GET returns the stored draft, PUT with
 * the right If-Match stores the body and bumps the version (M04 D8).
 */
function fakeServer(start: CanvasDocument, version = 3) {
  const state = { document: start, version, puts: [] as RequestInit[] }
  const fetchMock = vi.fn<typeof fetch>((input, init) => {
    const url = input as string
    if (url !== PATH) {
      return Promise.reject(new Error(`unexpected request: ${url}`))
    }
    if (init?.method === 'PUT') {
      state.puts.push(init)
      const headers = init.headers as Record<string, string>
      if (headers['If-Match'] !== `"${String(state.version)}"`) {
        return Promise.resolve(
          jsonResponse(
            {
              error: {
                code: 'stale_canvas_write',
                message: 'The canvas changed since it was loaded.',
              },
            },
            412,
          ),
        )
      }
      const body = JSON.parse(init.body as string) as CanvasDocument
      state.document = {
        semantic_graph: body.semantic_graph,
        layout: body.layout,
      }
      state.version += 1
      return Promise.resolve(jsonResponse({ version: state.version }))
    }
    return Promise.resolve(
      jsonResponse({
        version: state.version,
        schema_version: 1,
        ...state.document,
      }),
    )
  })
  vi.stubGlobal('fetch', fetchMock)
  return state
}

const inspector = () => screen.getByRole('complementary', { name: 'Inspector' })

async function renameNode(id: string, label: string) {
  fireEvent.click(await screen.findByTestId(`rf__node-${id}`))
  fireEvent.change(
    within(inspector()).getByRole('textbox', { name: 'Label' }),
    {
      target: { value: label },
    },
  )
}

describe('CanvasPanel', () => {
  beforeEach(() => {
    vi.unstubAllGlobals()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('loads the draft and shows it, with nothing to save', async () => {
    fakeServer(STORED)
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)

    expect((await screen.findByTestId('rf__node-n1')).textContent).toContain(
      'Browser',
    )
    expect(screen.getByText('All changes saved.')).toBeDefined()
    expect(
      screen.getByRole('button', { name: 'Save' }).hasAttribute('disabled'),
    ).toBe(true)
  })

  it('saves with If-Match and uses the new version for the next save', async () => {
    const server = fakeServer(STORED)
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)

    await renameNode('n1', 'Web app')
    expect(screen.getByText('Unsaved changes.')).toBeDefined()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('All changes saved.')).toBeDefined()

    await renameNode('n2', 'Gateway')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('All changes saved.')).toBeDefined()

    const ifMatch = server.puts.map(
      (init) => (init.headers as Record<string, string>)['If-Match'],
    )
    expect(ifMatch).toEqual(['"3"', '"4"'])
    expect(server.document.semantic_graph.nodes.map((n) => n.label)).toEqual([
      'Web app',
      'Gateway',
    ])
  })

  it('restores the saved graph and positions after a reload', async () => {
    const server = fakeServer(STORED)
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)
    await renameNode('n2', 'Orders API')
    fireEvent.click(
      within(screen.getByRole('group', { name: 'Add component' })).getByRole(
        'button',
        { name: 'Cache' },
      ),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await screen.findByText('All changes saved.')
    const savedLayout = server.document.layout

    // "Reload": a fresh panel loads from the server again.
    cleanup()
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)

    const n2 = await screen.findByTestId('rf__node-n2')
    expect(n2.textContent).toContain('Orders API')
    // jsdom writes the CSS value back with a space after the comma.
    expect(n2.style.transform).toBe('translate(310px, 120px)')
    const n3 = screen.getByTestId('rf__node-n3')
    expect(n3.textContent).toContain('Cache')
    expect(savedLayout.nodes).toHaveProperty('n3')
    const placed = savedLayout.nodes.n3
    expect(n3.style.transform).toBe(
      `translate(${String(placed.x)}px, ${String(placed.y)}px)`,
    )
    expect(screen.getByText('All changes saved.')).toBeDefined()
  })

  it('does not save while the canvas has a problem', async () => {
    const server = fakeServer(STORED)
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)
    await renameNode('n1', '')

    expect(
      screen.getByRole('button', { name: 'Save' }).hasAttribute('disabled'),
    ).toBe(true)
    expect(screen.getByText('Fix 1 problem before saving.')).toBeDefined()
    expect(server.puts).toEqual([])
  })

  it('shows a failed save and keeps the changes', async () => {
    const server = fakeServer(STORED)
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)
    await renameNode('n1', 'Web app')
    server.version = 9 // Another tab saved meanwhile.

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect((await screen.findByRole('alert')).textContent).toContain(
      'The canvas changed since it was loaded.',
    )
    expect(screen.getByText('Unsaved changes.')).toBeDefined()
    expect(
      within(inspector()).getByRole<HTMLInputElement>('textbox', {
        name: 'Label',
      }).value,
    ).toBe('Web app')
  })

  it('offers to load again when the draft cannot be loaded', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValue(
        jsonResponse({ version: 0, schema_version: 1, ...STORED }),
      )
    vi.stubGlobal('fetch', fetchMock)
    render(<CanvasPanel sessionId={SESSION} readOnly={false} />)

    fireEvent.click(
      await screen.findByRole('button', { name: 'Load the canvas again' }),
    )
    expect(await screen.findByTestId('rf__node-n1')).toBeDefined()
  })

  it('is read-only for a Completed session: no palette, no Save', async () => {
    fakeServer(STORED)
    render(<CanvasPanel sessionId={SESSION} readOnly />)

    await screen.findByTestId('rf__node-n1')
    expect(screen.queryByRole('group', { name: 'Add component' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(screen.getByText(/read-only/i)).toBeDefined()
  })

  it('turns read-only when the session completes while it is open', async () => {
    fakeServer(STORED)
    const { rerender } = render(
      <CanvasPanel sessionId={SESSION} readOnly={false} />,
    )
    await screen.findByRole('group', { name: 'Add component' })

    rerender(<CanvasPanel sessionId={SESSION} readOnly />)

    await waitFor(() => {
      expect(screen.queryByRole('group', { name: 'Add component' })).toBeNull()
    })
    expect(
      document.querySelectorAll('.react-flow__handle.connectable'),
    ).toHaveLength(0)
  })
})
