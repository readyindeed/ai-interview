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
import App from './App'
import { installReactFlowJsdom } from './canvas/testing/reactFlowJsdom'

const SESSION = '11111111-1111-4111-8111-111111111111'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function notFound(code: string): Response {
  return jsonResponse({ error: { code, message: code } }, 404)
}

const HISTORY = [
  {
    report_id: 'r1',
    session_id: SESSION,
    scenario_id: 'url-shortener',
    created_at: '2026-12-11T10:00:00Z',
    overall_score: '55.56',
  },
]

// GET /api/sessions (REA-88): one completed session with a report.
const SESSION_LIST = {
  items: [
    {
      id: SESSION,
      scenario_id: 'url-shortener',
      scenario_title: 'URL',
      provider: 'openai',
      status: 'completed',
      current_phase: 'completed',
      completion_kind: 'early_finish',
      created_at: '2026-11-30T10:00:00Z',
      updated_at: '2026-11-30T10:20:00Z',
      report_status: 'completed',
      usage_totals: {
        input_tokens: 0,
        output_tokens: 0,
        cached_input_tokens: 0,
        estimated_cost_usd: 0,
        incomplete: false,
      },
    },
  ],
  next_cursor: null,
}

const SESSION_DETAIL = {
  session: {
    id: SESSION,
    scenario_id: 'url-shortener',
    scenario_version: 2,
    provider: 'openai',
    status: 'active',
    state_version: 1,
    created_at: '2026-11-30T10:00:00Z',
  },
  messages: [
    {
      id: 'm1',
      turn_id: 't1',
      role: 'candidate',
      content: 'Stored message',
      created_at: '2026-11-30T10:00:01Z',
    },
  ],
  turns: [],
  usage_totals: {
    input_tokens: 0,
    output_tokens: 0,
    cached_input_tokens: 0,
    estimated_cost_usd: 0,
    incomplete: false,
  },
}

// GET /api/sessions/{id}/state (M02 D12): a fresh session in its first phase.
const SESSION_STATE = {
  status: 'active',
  completion_kind: null,
  current_phase: 'problem_introduction',
  phases: [
    'problem_introduction',
    'requirements_clarification',
    'capacity_estimation',
    'high_level_design',
    'deep_dive',
    'tradeoffs_wrapup',
  ].map((id, i) => ({
    id,
    state: i === 0 ? 'current' : 'pending',
    exit_reason: null,
  })),
  phase_turn_count: 0,
  phase_turn_limit: 3,
  soft_target_s: 180,
  active_elapsed_s: 0,
  over_soft_target: false,
  state_version: 1,
}

const PROVIDERS = [
  {
    provider: 'openai',
    key_configured: false,
    key_required: false,
    key_source: null,
    models: { fast: 'm', balanced: 'm', quality: 'm' },
    capability_status: null,
  },
]

// GET /api/sessions/{id}/canvas (M04 D8): one saved node.
const CANVAS = {
  version: 2,
  schema_version: 1,
  semantic_graph: {
    schema_version: 1,
    nodes: [{ id: 'n1', type: 'client', label: 'Browser' }],
    edges: [],
  },
  layout: { nodes: { n1: { x: 0, y: 0 } }, edges: {} },
}

beforeAll(() => {
  installReactFlowJsdom()
})

// The session id lives in the URL hash (no router, M00 D4), so reloading the
// page returns to the same chat instead of the setup view (REA-86 review).
/** A turn stream that completes at once (M01 D8 envelope). */
function completedTurn(): Response {
  const block = (type: string, seq: number, data: unknown) =>
    `event: ${type}\ndata: ${JSON.stringify({ type, seq, turn_id: 't2', data })}\n\n`
  return new Response(
    block('turn_started', 1, { session_id: SESSION, attempt: 1 }) +
      block('turn_completed', 2, { assistant_message_id: 'm2' }),
    { headers: { 'Content-Type': 'text/event-stream' } },
  )
}

describe('App', () => {
  const fetchMock = vi.fn<typeof fetch>()
  let sessionState: typeof SESSION_STATE
  // The canvas PUTs and turn POSTs the page sent, in order.
  let writes: { method: string; url: string; body: unknown }[]
  let canvasVersion: number
  // The next turn POST answers this refusal instead of a stream.
  let turnRefusal: Response | null

  beforeEach(() => {
    turnRefusal = null
    sessionState = SESSION_STATE
    writes = []
    canvasVersion = CANVAS.version
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      if (init?.method === 'PUT' && url === `/api/sessions/${SESSION}/canvas`) {
        writes.push({
          method: 'PUT',
          url,
          body: JSON.parse(init.body as string),
        })
        canvasVersion += 1
        return Promise.resolve(jsonResponse({ version: canvasVersion }))
      }
      if (init?.method === 'POST' && url === `/api/sessions/${SESSION}/turns`) {
        writes.push({
          method: 'POST',
          url,
          body: JSON.parse(init.body as string),
        })
        if (turnRefusal !== null) return Promise.resolve(turnRefusal)
        return Promise.resolve(completedTurn())
      }
      if (init?.method === 'POST' && url === '/api/sessions') {
        return Promise.resolve(jsonResponse({ id: SESSION }, 201))
      }
      if (url === '/api/health')
        return Promise.resolve(jsonResponse({ status: 'ok' }))
      if (url === '/api/ready')
        return Promise.resolve(jsonResponse({ status: 'ready' }))
      if (url === '/api/settings/providers')
        return Promise.resolve(jsonResponse(PROVIDERS))
      if (url === '/api/settings/debug-tracing')
        return Promise.resolve(jsonResponse({ enabled: false }))
      if (url === '/api/scenarios') {
        return Promise.resolve(
          jsonResponse([
            { id: 'url-shortener', title: 'URL', version: 2, summary: '' },
          ]),
        )
      }
      if (url === '/api/scenarios/url-shortener') {
        return Promise.resolve(
          jsonResponse({
            id: 'url-shortener',
            title: 'URL',
            version: 2,
            problem_markdown: 'P',
          }),
        )
      }
      if (url === '/api/scenarios/url-shortener/lesson') {
        return Promise.resolve(
          jsonResponse({
            id: 'url-shortener',
            scenario_id: 'url-shortener',
            version: 1,
            title: 'Lesson title',
            markdown: '## Lesson section\n\nLesson text.',
          }),
        )
      }
      if (url === '/api/sessions?limit=20')
        return Promise.resolve(jsonResponse(SESSION_LIST))
      if (url === `/api/sessions/${SESSION}`)
        return Promise.resolve(jsonResponse(SESSION_DETAIL))
      if (url === `/api/sessions/${SESSION}/state`)
        return Promise.resolve(jsonResponse(sessionState))
      if (url === `/api/sessions/${SESSION}/canvas`)
        return Promise.resolve(jsonResponse(CANVAS))
      // Reports (REA-73): one in the history, no job and no report for SESSION.
      if (url === '/api/reports?scenario_id=url-shortener')
        return Promise.resolve(jsonResponse(HISTORY))
      if (url === `/api/sessions/${SESSION}/report`)
        return Promise.resolve(notFound('report_not_found'))
      if (url === `/api/sessions/${SESSION}/report-job`)
        return Promise.resolve(notFound('report_job_not_found'))
      return Promise.reject(new Error(`unexpected request: ${url}`))
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
    window.location.hash = ''
  })

  it('opens the chat of the session named in the URL hash', async () => {
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    expect(await screen.findByText('Stored message')).toBeDefined()
  })

  it('shows debug tracing in the setup view only (REA-50)', async () => {
    render(<App />)
    expect(
      await screen.findByRole('checkbox', { name: 'Debug tracing' }),
    ).toBeDefined()

    window.location.hash = `#/session/${SESSION}`
    cleanup()
    render(<App />)
    expect(await screen.findByText('Stored message')).toBeDefined()
    expect(screen.queryByRole('checkbox', { name: 'Debug tracing' })).toBeNull()
  })

  it('shows the design canvas next to the chat, editable in an active session', async () => {
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    const canvas = await screen.findByRole('region', { name: 'Design canvas' })
    expect(await within(canvas).findByText('Browser')).toBeDefined()
    expect(
      await within(canvas).findByRole('group', { name: 'Add component' }),
    ).toBeDefined()
  })

  it('saves the canvas before a turn and sends the saved version (M04 D10)', async () => {
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    const canvas = await screen.findByRole('region', { name: 'Design canvas' })
    fireEvent.click(await within(canvas).findByTestId('rf__node-n1'))
    fireEvent.change(
      within(
        within(canvas).getByRole('complementary', { name: 'Inspector' }),
      ).getByRole('textbox', { name: 'Label' }),
      { target: { value: 'Web app' } },
    )
    expect(within(canvas).getByTestId('canvas-status').textContent).toBe(
      'Unsaved',
    )

    // Send at once, long before the 1000 ms autosave debounce.
    fireEvent.change(screen.getByRole('textbox', { name: 'Your message' }), {
      target: { value: 'Here is my design' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    await waitFor(() => {
      expect(writes.map((w) => w.method)).toEqual(['PUT', 'POST'])
    })
    const [put, post] = writes
    expect(
      (put.body as { semantic_graph: { nodes: { label: string }[] } })
        .semantic_graph.nodes[0].label,
    ).toBe('Web app')
    // The turn carries exactly the version the flush saved.
    expect(post.body).toMatchObject({
      content: 'Here is my design',
      canvas_version: 3,
    })
    expect(within(canvas).getByTestId('canvas-status').textContent).toBe(
      'Saved',
    )
  })

  it('sends the loaded version when the canvas has no unsaved change', async () => {
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    const canvas = await screen.findByRole('region', { name: 'Design canvas' })
    await within(canvas).findByTestId('canvas-status')
    fireEvent.change(screen.getByRole('textbox', { name: 'Your message' }), {
      target: { value: 'Hello' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(writes.map((w) => w.method)).toEqual(['POST'])
    })
    expect(writes[0].body).toMatchObject({ canvas_version: 2 })
  })

  it('shows the canvas read-only once the session is completed', async () => {
    sessionState = {
      ...SESSION_STATE,
      status: 'completed',
      completion_kind: 'early_finish',
      current_phase: 'completed',
    } as unknown as typeof SESSION_STATE
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    const canvas = await screen.findByRole('region', { name: 'Design canvas' })
    expect(await within(canvas).findByText(/read-only/)).toBeDefined()
    expect(
      within(canvas).queryByRole('group', { name: 'Add component' }),
    ).toBeNull()
    expect(within(canvas).queryByRole('button', { name: 'Save' })).toBeNull()
  })

  it('ignores a hash that is not a session id', async () => {
    window.location.hash = '#/session/<script>'
    render(<App />)
    expect(
      await screen.findByRole('button', { name: 'Start interview' }),
    ).toBeDefined()
  })

  it('puts a started session in the hash, and clears it for a new interview', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('radio', { name: /URL/ }))
    const start = screen.getByRole('button', { name: 'Start interview' })
    await waitFor(() => {
      expect(start.hasAttribute('disabled')).toBe(false)
    })
    fireEvent.click(start)
    expect(await screen.findByText('Stored message')).toBeDefined()
    expect(window.location.hash).toBe(`#/session/${SESSION}`)

    fireEvent.click(screen.getByRole('button', { name: 'New interview' }))
    expect(window.location.hash).toBe('')
  })

  it('opens the report view named in the URL hash (M06 A12)', async () => {
    window.location.hash = `#/session/${SESSION}/report`
    render(<App />)
    expect(await screen.findByText(/No report was requested/)).toBeDefined()
    // Reading the view never requests a report.
    expect(
      fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST'),
    ).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Back to interview' }))
    expect(await screen.findByText('Stored message')).toBeDefined()
    expect(window.location.hash).toBe(`#/session/${SESSION}`)
  })

  it('opens a past report from the history of the chosen scenario', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('radio', { name: /URL/ }))
    fireEvent.click(await screen.findByRole('button', { name: /Report of/ }))
    expect(await screen.findByText(/No report was requested/)).toBeDefined()
    expect(window.location.hash).toBe(`#/session/${SESSION}/report`)
  })

  it('opens the lesson of the chosen scenario and returns to it (REA-83)', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('radio', { name: /URL/ }))
    fireEvent.click(
      await screen.findByRole('button', { name: 'Read the lesson' }),
    )
    expect(
      await screen.findByRole('heading', { name: 'Lesson title' }),
    ).toBeDefined()
    expect(screen.getByText('Lesson text.')).toBeDefined()
    // A state-based view: the URL does not change, setup is hidden.
    expect(window.location.hash).toBe('')
    expect(screen.queryByRole('button', { name: 'Start interview' })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Back to scenarios' }))
    const radio = await screen.findByRole('radio', { name: /URL/ })
    // The selection survives the round trip.
    expect((radio as HTMLInputElement).checked).toBe(true)
  })

  it('opens a past session or its report from the session history (REA-88)', async () => {
    render(<App />)
    const history = await screen.findByRole('region', {
      name: 'Past interviews',
    })
    const row = await within(history).findByRole('listitem')
    expect(row.textContent).toContain('Finished early')

    fireEvent.click(within(row).getByRole('button', { name: 'Open report' }))
    expect(await screen.findByText(/No report was requested/)).toBeDefined()
    expect(window.location.hash).toBe(`#/session/${SESSION}/report`)

    fireEvent.click(screen.getByRole('button', { name: 'New interview' }))
    const again = await screen.findByRole('region', { name: 'Past interviews' })
    fireEvent.click(
      within(await within(again).findByRole('listitem')).getByRole('button', {
        name: 'Open interview',
      }),
    )
    expect(await screen.findByText('Stored message')).toBeDefined()
    expect(window.location.hash).toBe(`#/session/${SESSION}`)
  })

  it('inspecting keeps the chat and canvas mounted: a running turn is not aborted (REA-93)', async () => {
    const base = fetchMock.getMockImplementation()
    if (base === undefined) throw new Error('no fetch mock')
    let turnSignal: AbortSignal | null = null
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      if (init?.method === 'POST' && url === `/api/sessions/${SESSION}/turns`) {
        // A turn that is still streaming: it never answers.
        turnSignal = init.signal ?? null
        return new Promise<Response>(() => undefined)
      }
      if (url === `/api/inspector/sessions/${SESSION}/executions`)
        return Promise.resolve(
          jsonResponse({
            session: { ...SESSION_DETAIL.session, current_phase: 'x' },
            call_count: 0,
            usage_totals: SESSION_DETAIL.usage_totals,
            turns: [],
            phase_summaries: [],
            report_jobs: [],
            other_calls: [],
          }),
        )
      return base(input, init)
    })
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    const canvas = await screen.findByRole('region', { name: 'Design canvas' })
    const status = await within(canvas).findByTestId('canvas-status')
    const transcript = screen.getByRole('region', { name: 'Transcript' })
    fireEvent.change(screen.getByRole('textbox', { name: 'Your message' }), {
      target: { value: 'Still thinking' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(turnSignal).not.toBeNull()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Inspect executions' }))
    expect((await screen.findByTestId('call-count')).textContent).toBe('0')
    // Hidden, not unmounted: the same nodes, and the turn's request is alive.
    expect(transcript.isConnected).toBe(true)
    expect(status.isConnected).toBe(true)
    expect(transcript.closest('[hidden]')).not.toBeNull()
    expect((turnSignal as AbortSignal | null)?.aborted).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: 'Close inspector' }))
    expect(screen.queryByTestId('call-count')).toBeNull()
    expect(screen.getByRole('region', { name: 'Transcript' })).toBe(transcript)
    expect(transcript.closest('[hidden]')).toBeNull()
    expect((turnSignal as AbortSignal | null)?.aborted).toBe(false)
    expect(window.location.hash).toBe(`#/session/${SESSION}`)
  })

  it('a missing key in the chat opens the provider settings (REA-88, A11)', async () => {
    turnRefusal = jsonResponse(
      {
        error: {
          code: 'provider_key_missing',
          message: 'No API key is configured for this provider.',
        },
      },
      409,
    )
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    await screen.findByText('Stored message')
    // The chat view hides the settings until an error asks for them.
    expect(screen.queryByRole('region', { name: '2. Provider' })).toBeNull()
    fireEvent.change(screen.getByRole('textbox', { name: 'Your message' }), {
      target: { value: 'Hello' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain(
      'No API key is configured for this provider. Open the provider settings',
    )
    expect(within(alert).queryByRole('button', { name: 'Retry' })).toBeNull()
    fireEvent.click(
      within(alert).getByRole('button', { name: 'Open provider settings' }),
    )
    expect(
      await screen.findByRole('region', { name: '2. Provider' }),
    ).toBeDefined()
    expect(screen.getByRole('group', { name: 'OpenAI' })).toBeDefined()
  })
})
