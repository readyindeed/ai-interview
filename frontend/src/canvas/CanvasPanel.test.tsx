import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { createElement } from 'react'
import { NodeChangeset } from '@xyflow/react'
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
import type { CanvasDocument, ComponentNode } from './model'
import { installReactFlowJsdom } from './testing/reactFlowJsdom'
import { useCanvasAutosave } from './useCanvasAutosave'

// The real ReactFlow renders, but its props are captured: jsdom cannot drag a
// node (d3-drag needs a real window), so the drag test sends the same node
// changes React Flow sends during a drag. Real drags run in e2e/canvas.spec.ts.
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

function jsonResponse(
  body: unknown,
  status = 200,
  headers: Record<string, string> = {},
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  })
}

function refusal(
  status: number,
  code: string,
  extra: Record<string, unknown> = {},
  headers: Record<string, string> = {},
): Response {
  return jsonResponse(
    { error: { code, message: `Refused: ${code}.`, ...extra } },
    status,
    headers,
  )
}

interface Put {
  ifMatch: string | undefined
  body: CanvasDocument
  keepalive: boolean
  signal: AbortSignal | null | undefined
}

/**
 * A tiny in-memory canvas endpoint (M04 D8): GET returns the stored draft;
 * PUT with the right If-Match stores the body and bumps the version, and a
 * wrong one answers 412 with the current ETag. `nextPut` overrides the
 * answer of the next PUTs, in order.
 */
function fakeServer(start: CanvasDocument, version = 3) {
  const state = {
    document: start,
    version,
    puts: [] as Put[],
    gets: 0,
    nextPut: [] as (Response | Error | 'hang')[],
    // The next GETs fail without an answer (the network is down).
    failGets: 0,
  }
  const fetchMock = vi.fn<typeof fetch>((input, init) => {
    const url = input as string
    if (url !== PATH) {
      return Promise.reject(new Error(`unexpected request: ${url}`))
    }
    if (init?.method === 'PUT') {
      const headers = init.headers as Record<string, string>
      state.puts.push({
        ifMatch: headers['If-Match'],
        body: JSON.parse(init.body as string) as CanvasDocument,
        keepalive: init.keepalive === true,
        signal: init.signal,
      })
      const forced = state.nextPut.shift()
      if (forced === 'hang') return new Promise<Response>(() => undefined)
      if (forced instanceof Error) return Promise.reject(forced)
      if (forced !== undefined) return Promise.resolve(forced)
      if (headers['If-Match'] !== `"${String(state.version)}"`) {
        return Promise.resolve(
          refusal(
            412,
            'stale_canvas_write',
            {},
            {
              ETag: `"${String(state.version)}"`,
            },
          ),
        )
      }
      const body = JSON.parse(init.body as string) as CanvasDocument
      state.document = {
        semantic_graph: body.semantic_graph,
        layout: body.layout,
      }
      state.version += 1
      return Promise.resolve(
        jsonResponse({ version: state.version }, 200, {
          ETag: `"${String(state.version)}"`,
        }),
      )
    }
    state.gets += 1
    if (state.failGets > 0) {
      state.failGets -= 1
      return Promise.reject(new TypeError('Failed to fetch'))
    }
    return Promise.resolve(
      jsonResponse(
        { version: state.version, schema_version: 1, ...state.document },
        200,
        { ETag: `"${String(state.version)}"` },
      ),
    )
  })
  vi.stubGlobal('fetch', fetchMock)
  return state
}

/** The page wiring: the hook owns load and save, the panel shows them. */
function Harness({ readOnly = false }: { readOnly?: boolean }) {
  const autosave = useCanvasAutosave(SESSION)
  return <CanvasPanel autosave={autosave} readOnly={readOnly} />
}

const inspector = () => screen.getByRole('complementary', { name: 'Inspector' })
const status = () => screen.getByTestId('canvas-status').textContent

async function renameNode(id: string, label: string) {
  fireEvent.click(await screen.findByTestId(`rf__node-${id}`))
  fireEvent.change(
    within(inspector()).getByRole('textbox', { name: 'Label' }),
    { target: { value: label } },
  )
}

/** Run the timers (debounce, backoff) and the promises they start. */
async function elapse(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

describe('CanvasPanel with autosave (M04 D9)', () => {
  beforeEach(() => {
    vi.unstubAllGlobals()
    // Fake timers that also follow real time, so Testing Library's polling
    // (findBy, waitFor) keeps working.
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('loads the draft and shows it as saved', async () => {
    fakeServer(STORED)
    render(<Harness />)

    expect((await screen.findByTestId('rf__node-n1')).textContent).toContain(
      'Browser',
    )
    expect(status()).toBe('Saved')
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  })

  it('saves 1000 ms after an edit, with If-Match, and chains the versions', async () => {
    const server = fakeServer(STORED)
    render(<Harness />)

    await renameNode('n1', 'Web app')
    expect(status()).toBe('Unsaved')
    // These timers also follow real time, so the exact 1000 ms boundary is
    // checked in autosave.test.ts (pure fake timers); here, half of it.
    await elapse(500)
    expect(server.puts).toHaveLength(0)
    await elapse(500)
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })

    await renameNode('n2', 'Gateway')
    await elapse(1000)
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })

    expect(server.puts.map((put) => put.ifMatch)).toEqual(['"3"', '"4"'])
    expect(server.document.semantic_graph.nodes.map((n) => n.label)).toEqual([
      'Web app',
      'Gateway',
    ])
  })

  it('a node drag saves nothing while it runs and once when it stops', async () => {
    const server = fakeServer(STORED)
    render(<Harness />)
    await screen.findByTestId('rf__node-n1')
    const onNodesChange = flow.props?.onNodesChange as (
      changes: NodeChangeset<ComponentNode>,
    ) => void

    // React Flow reports a dragged node's position with `dragging: true`.
    // Six seconds of dragging pass both the debounce and the max wait.
    for (let step = 1; step <= 12; step += 1) {
      act(() => {
        onNodesChange(
          new NodeChangeset<ComponentNode>([
            {
              type: 'position',
              id: 'n1',
              position: { x: 10 + step * 10, y: 20 },
              dragging: true,
            },
          ]),
        )
      })
      await elapse(500)
    }
    expect(server.puts).toHaveLength(0)

    // The drag stops: React Flow sends the last position with `dragging: false`.
    act(() => {
      onNodesChange(
        new NodeChangeset<ComponentNode>([
          {
            type: 'position',
            id: 'n1',
            position: { x: 130, y: 20 },
            dragging: false,
          },
        ]),
      )
    })
    await elapse(500) // the debounce runs from the drag stop
    expect(server.puts).toHaveLength(0)
    await elapse(500)
    await waitFor(() => {
      expect(server.puts).toHaveLength(1)
    })
    expect(server.puts[0].body.layout.nodes.n1).toEqual({ x: 130, y: 20 })
    await elapse(10_000)
    expect(server.puts).toHaveLength(1)
  })

  it('restores the saved graph and positions after a reload', async () => {
    const server = fakeServer(STORED)
    render(<Harness />)
    await renameNode('n2', 'Orders API')
    fireEvent.click(
      within(screen.getByRole('group', { name: 'Add component' })).getByRole(
        'button',
        { name: 'Cache' },
      ),
    )
    await elapse(1000)
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })
    const savedLayout = server.document.layout

    // "Reload": a fresh page loads from the server again.
    cleanup()
    render(<Harness />)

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
  })

  it('does not save while the canvas has a problem, and saves once it is fixed', async () => {
    const server = fakeServer(STORED)
    render(<Harness />)
    await renameNode('n1', '')

    expect(status()).toBe('Invalid')
    expect(screen.getByText('Fix 1 problem to save the canvas.')).toBeDefined()
    await elapse(10_000)
    expect(server.puts).toHaveLength(0)

    await renameNode('n1', 'Web app')
    await elapse(1000)
    await waitFor(() => {
      expect(server.puts).toHaveLength(1)
    })
  })

  it('retries a failed save and shows Retrying meanwhile', async () => {
    const server = fakeServer(STORED)
    server.nextPut.push(refusal(503, 'not_ready'))
    render(<Harness />)
    await renameNode('n1', 'Web app')
    await elapse(1000)
    await waitFor(() => {
      expect(status()).toBe('Retrying')
    })
    await elapse(2000)
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })
    expect(server.puts).toHaveLength(2)
  })

  describe('412: another tab saved', () => {
    async function openConflict(server: ReturnType<typeof fakeServer>) {
      render(<Harness />)
      await renameNode('n1', 'Mine')
      server.version = 9 // Another tab saved meanwhile.
      server.document = {
        ...STORED,
        semantic_graph: {
          ...STORED.semantic_graph,
          nodes: [
            { id: 'n1', type: 'client', label: 'Theirs' },
            { id: 'n2', type: 'service', label: 'API' },
          ],
        },
      }
      await elapse(1000)
      return screen.findByRole('alert')
    }

    it('shows the conflict banner and pauses autosave', async () => {
      const server = fakeServer(STORED)
      const banner = await openConflict(server)
      expect(status()).toBe('Conflict')
      expect(banner.textContent).toContain('changed somewhere else')
      expect(
        within(banner).getByRole('button', { name: 'Load latest' }),
      ).toBeDefined()
      // Local edits stay, and are not sent.
      await renameNode('n2', 'Mine too')
      await elapse(10_000)
      expect(server.puts).toHaveLength(1)
      expect(
        within(inspector()).getByRole<HTMLInputElement>('textbox', {
          name: 'Label',
        }).value,
      ).toBe('Mine too')
    })

    it('"Load latest" replaces the local canvas with the server draft', async () => {
      const server = fakeServer(STORED)
      const banner = await openConflict(server)
      fireEvent.click(
        within(banner).getByRole('button', { name: 'Load latest' }),
      )

      await waitFor(() => {
        expect(screen.getByTestId('rf__node-n1').textContent).toContain(
          'Theirs',
        )
      })
      expect(status()).toBe('Saved')
      expect(screen.queryByRole('alert')).toBeNull()

      // Autosave runs again from the loaded version.
      await renameNode('n2', 'Gateway')
      await elapse(1000)
      await waitFor(() => {
        expect(server.puts).toHaveLength(2)
      })
      expect(server.puts[1].ifMatch).toBe('"9"')
    })

    it('says so when "Load latest" fails, and keeps the conflict', async () => {
      const server = fakeServer(STORED)
      const banner = await openConflict(server)
      server.failGets = 1
      fireEvent.click(
        within(banner).getByRole('button', { name: 'Load latest' }),
      )

      expect(
        await screen.findByText(
          'The latest canvas could not be loaded. Try again.',
        ),
      ).toBeDefined()
      expect(status()).toBe('Conflict')
      expect(
        within(inspector()).getByRole<HTMLInputElement>('textbox', {
          name: 'Label',
        }).value,
      ).toBe('Mine')
    })

    it('"Overwrite" sends the local canvas with the server ETag and succeeds', async () => {
      const server = fakeServer(STORED)
      const banner = await openConflict(server)
      fireEvent.click(within(banner).getByRole('button', { name: 'Overwrite' }))

      await waitFor(() => {
        expect(status()).toBe('Saved')
      })
      expect(server.puts[1].ifMatch).toBe('"9"')
      expect(server.version).toBe(10)
      expect(server.document.semantic_graph.nodes[0].label).toBe('Mine')
      expect(screen.queryByRole('alert')).toBeNull()
    })
  })

  it('422 keeps the local canvas, marks the node and waits for the next edit', async () => {
    const server = fakeServer(STORED)
    server.nextPut.push(
      refusal(422, 'invalid_canvas_graph', {
        details: [{ path: 'semantic_graph.nodes[1].label', code: 'too_long' }],
      }),
    )
    render(<Harness />)
    await renameNode('n1', 'Web app')
    await elapse(1000)

    const alert = await screen.findByRole('alert')
    expect(status()).toBe('Invalid')
    expect(alert.textContent).toContain('n2')
    expect(
      screen.getByTestId('rf__node-n2').querySelector('.has-issue'),
    ).not.toBeNull()
    // The Inspector shows the problem next to the field of n2.
    fireEvent.click(screen.getByTestId('rf__node-n2'))
    expect(within(inspector()).getByText('Too long.')).toBeDefined()
    // Local state is kept.
    fireEvent.click(screen.getByTestId('rf__node-n1'))
    expect(
      within(inspector()).getByRole<HTMLInputElement>('textbox', {
        name: 'Label',
      }).value,
    ).toBe('Web app')

    await elapse(60_000)
    expect(server.puts).toHaveLength(1)

    await renameNode('n1', 'Web app 2')
    await elapse(1000)
    await waitFor(() => {
      expect(server.puts).toHaveLength(2)
    })
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })
  })

  it('413 says the canvas is too large and does not retry', async () => {
    const server = fakeServer(STORED)
    server.nextPut.push(refusal(413, 'payload_too_large'))
    render(<Harness />)
    await renameNode('n1', 'Web app')
    await elapse(1000)

    expect((await screen.findByRole('alert')).textContent).toContain(
      'too large',
    )
    await elapse(60_000)
    expect(server.puts).toHaveLength(1)
  })

  it('409 session_completed makes the canvas read-only and stops saving', async () => {
    const server = fakeServer(STORED)
    server.nextPut.push(refusal(409, 'session_completed'))
    render(<Harness />)
    await renameNode('n1', 'Web app')
    await elapse(1000)

    await waitFor(() => {
      expect(screen.queryByRole('group', { name: 'Add component' })).toBeNull()
    })
    expect(screen.getByText(/read-only/i)).toBeDefined()
    await elapse(60_000)
    expect(server.puts).toHaveLength(1)
  })

  it('offers to load again when the draft cannot be loaded', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValue(
        jsonResponse({ version: 0, schema_version: 1, ...STORED }),
      )
    vi.stubGlobal('fetch', fetchMock)
    render(<Harness />)

    fireEvent.click(
      await screen.findByRole('button', { name: 'Load the canvas again' }),
    )
    expect(await screen.findByTestId('rf__node-n1')).toBeDefined()
  })

  it('is read-only for a Completed session: no palette, no status', async () => {
    fakeServer(STORED)
    render(<Harness readOnly />)

    await screen.findByTestId('rf__node-n1')
    expect(screen.queryByRole('group', { name: 'Add component' })).toBeNull()
    expect(screen.queryByTestId('canvas-status')).toBeNull()
    expect(screen.getByText(/read-only/i)).toBeDefined()
  })

  it('turns read-only when the session completes while it is open', async () => {
    fakeServer(STORED)
    const { rerender } = render(<Harness />)
    await screen.findByRole('group', { name: 'Add component' })

    rerender(<Harness readOnly />)

    await waitFor(() => {
      expect(screen.queryByRole('group', { name: 'Add component' })).toBeNull()
    })
    expect(
      document.querySelectorAll('.react-flow__handle.connectable'),
    ).toHaveLength(0)
  })

  describe('leaving the page', () => {
    it('pagehide sends the unsaved canvas once with keepalive', async () => {
      const server = fakeServer(STORED)
      render(<Harness />)
      await renameNode('n1', 'Web app')

      window.dispatchEvent(new Event('pagehide'))

      expect(server.puts).toHaveLength(1)
      expect(server.puts[0]).toMatchObject({ ifMatch: '"3"', keepalive: true })
      expect(server.puts[0].body.semantic_graph.nodes[0].label).toBe('Web app')
    })

    it('pagehide sends nothing when everything is saved', async () => {
      const server = fakeServer(STORED)
      render(<Harness />)
      await screen.findByTestId('rf__node-n1')
      window.dispatchEvent(new Event('pagehide'))
      expect(server.puts).toHaveLength(0)
    })

    it('pagehide skips a canvas over 60 KiB', async () => {
      // 100 nodes with 8 attributes of 100 characters: about 90 KiB.
      const big: CanvasDocument = {
        semantic_graph: {
          schema_version: 1,
          nodes: Array.from({ length: 100 }, (_, i) => ({
            id: `n${String(i + 1)}`,
            type: 'service' as const,
            label: `Service ${String(i + 1)}`,
            attributes: Object.fromEntries(
              Array.from({ length: 8 }, (_, k) => [
                `key_${String(k)}`,
                'x'.repeat(100),
              ]),
            ),
          })),
          edges: [],
        },
        layout: { nodes: {}, edges: {} },
      }
      const server = fakeServer(big)
      render(<Harness />)
      await renameNode('n1', 'Changed')

      window.dispatchEvent(new Event('pagehide'))
      expect(server.puts).toHaveLength(0)
    })

    it('unmounting aborts the save in flight and sends the rest with keepalive', async () => {
      const server = fakeServer(STORED)
      server.nextPut.push('hang')
      const { unmount } = render(<Harness />)
      await renameNode('n1', 'Web app')
      await elapse(1000)
      expect(server.puts).toHaveLength(1)
      await renameNode('n2', 'Gateway')

      unmount()

      expect(server.puts[0].signal?.aborted).toBe(true)
      expect(server.puts).toHaveLength(2)
      expect(server.puts[1]).toMatchObject({ keepalive: true, ifMatch: '"3"' })
    })
  })

  it('never writes canvas data to browser storage', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    const open = vi.fn()
    vi.stubGlobal('indexedDB', { open, deleteDatabase: vi.fn() })
    const server = fakeServer(STORED)
    server.nextPut.push(refusal(503, 'not_ready'))
    render(<Harness />)

    // Save, retry, conflict, overwrite and pagehide: every path that keeps
    // unsaved work.
    await renameNode('n1', 'Web app')
    await elapse(1000)
    await elapse(2000)
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })
    server.version = 20
    await renameNode('n2', 'Gateway')
    await elapse(1000)
    const banner = await screen.findByRole('alert')
    fireEvent.click(within(banner).getByRole('button', { name: 'Overwrite' }))
    await waitFor(() => {
      expect(status()).toBe('Saved')
    })
    await renameNode('n2', 'Gateway 2')
    window.dispatchEvent(new Event('pagehide'))

    expect(setItem).not.toHaveBeenCalled()
    expect(open).not.toHaveBeenCalled()
    expect(window.localStorage.length).toBe(0)
    expect(window.sessionStorage.length).toBe(0)
  })
})
