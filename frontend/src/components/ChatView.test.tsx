import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type {
  InterviewPhase,
  SessionDetail,
  SessionStateView,
  TurnInfo,
} from '../api/interview'
import { FlushError } from '../canvas/autosave'
import ChatView from './ChatView'
import { expectInert, HOSTILE_MARKDOWN } from '../test/hostileContent'

const SESSION = '11111111-1111-4111-8111-111111111111'
const TURN = '22222222-2222-4222-8222-222222222222'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function detail(over: Partial<SessionDetail> = {}): SessionDetail {
  return {
    session: {
      id: SESSION,
      scenario_id: 'url-shortener',
      scenario_version: 2,
      provider: 'openai',
      status: 'active',
      state_version: 1,
      created_at: '2026-11-30T10:00:00Z',
    },
    messages: [],
    turns: [],
    usage_totals: {
      input_tokens: 0,
      output_tokens: 0,
      cached_input_tokens: 0,
      estimated_cost_usd: 0,
      incomplete: false,
    },
    ...over,
  }
}

const PHASE_IDS: InterviewPhase[] = [
  'problem_introduction',
  'requirements_clarification',
  'capacity_estimation',
  'high_level_design',
  'deep_dive',
  'tradeoffs_wrapup',
]

/** The committed state with `current` as the current phase (earlier ones done). */
function stateView(
  over: Partial<SessionStateView> = {},
  current: InterviewPhase = 'problem_introduction',
): SessionStateView {
  const index = PHASE_IDS.indexOf(current)
  return {
    status: 'active',
    completion_kind: null,
    current_phase: current,
    phases: PHASE_IDS.map((id, i) => ({
      id,
      state: i < index ? 'done' : i === index ? 'current' : 'pending',
      exit_reason: i < index ? 'candidate_request' : null,
    })),
    phase_turn_count: 0,
    phase_turn_limit: 3,
    soft_target_s: 180,
    active_elapsed_s: 0,
    over_soft_target: false,
    state_version: 1,
    ...over,
  }
}

function block(type: string, seq: number, data: unknown): string {
  const envelope = JSON.stringify({ type, seq, turn_id: TURN, data })
  return `event: ${type}\nid: ${String(seq)}\ndata: ${envelope}\n\n`
}

/** An SSE response the test writes to step by step; aborting the fetch errors it. */
function controlledStream(signal: AbortSignal | null | undefined) {
  const encoder = new TextEncoder()
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c
    },
  })
  signal?.addEventListener('abort', () => {
    controller.error(new DOMException('aborted', 'AbortError'))
  })
  return {
    response: new Response(body, {
      headers: { 'Content-Type': 'text/event-stream' },
    }),
    send: (text: string) => {
      controller.enqueue(encoder.encode(text))
    },
    close: () => {
      controller.close()
    },
  }
}

type Stream = ReturnType<typeof controlledStream>

describe('ChatView', () => {
  const fetchMock = vi.fn<typeof fetch>()
  let streams: Stream[]
  let session: SessionDetail
  let posts: { url: string; init: RequestInit | undefined }[]
  // Answers for the next session GETs, in order; then `session`. An Error rejects.
  let gets: (SessionDetail | Error)[]
  // The same for `GET .../state`; then `sessionState`.
  let sessionState: SessionStateView
  let stateGets: (SessionStateView | Error)[]
  let getUrls: string[]
  // The next POST fails before any response (the connection dropped).
  let dropNextPost: boolean
  // Answers for the next POSTs, in order, before any stream is opened.
  let postAnswers: Response[]

  beforeEach(() => {
    streams = []
    posts = []
    gets = []
    sessionState = stateView()
    stateGets = []
    getUrls = []
    dropNextPost = false
    postAnswers = []
    session = detail()
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      if (init?.method === 'POST') {
        posts.push({ url, init })
        if (dropNextPost) {
          dropNextPost = false
          return Promise.reject(new TypeError('Failed to fetch'))
        }
        const answer = postAnswers.shift()
        if (answer !== undefined) return Promise.resolve(answer)
        const stream = controlledStream(init.signal)
        streams.push(stream)
        return Promise.resolve(stream.response)
      }
      getUrls.push(url)
      if (url.endsWith('/state')) {
        const nextState = stateGets.shift()
        if (nextState instanceof Error) return Promise.reject(nextState)
        return Promise.resolve(jsonResponse(nextState ?? sessionState))
      }
      const next = gets.shift()
      if (next instanceof Error) return Promise.reject(next)
      return Promise.resolve(jsonResponse(next ?? session))
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  async function send(text: string) {
    render(
      <ChatView
        sessionId={SESSION}
        onConfigureKey={() => undefined}
        pollDelayMs={5}
      />,
    )
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: text } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(streams).toHaveLength(1)
    })
    return streams[0]
  }

  it('sends the message with a new client_turn_id', async () => {
    await send('Hello')
    const body = JSON.parse(posts[0].init?.body as string) as Record<
      string,
      string
    >
    expect(posts[0].url).toBe(`/api/sessions/${SESSION}/turns`)
    expect(body.content).toBe('Hello')
    expect(body.client_turn_id).toMatch(/^[0-9a-f-]{36}$/)
  })

  it('shows the streamed text as it arrives', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
      stream.send(block('message_delta', 2, { text: 'Who are ' }))
    })
    expect(await screen.findByText('Who are')).toBeDefined()
    act(() => {
      stream.send(block('message_delta', 3, { text: 'the users?' }))
    })
    expect(await screen.findByText('Who are the users?')).toBeDefined()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeDefined()

    // On completion the page reloads the stored transcript.
    session = detail({
      messages: [
        {
          id: 'm1',
          turn_id: TURN,
          role: 'candidate',
          content: 'Hello',
          created_at: '2026-11-30T10:00:01Z',
        },
        {
          id: 'm2',
          turn_id: TURN,
          role: 'assistant',
          content: 'Who are the users?',
          created_at: '2026-11-30T10:00:02Z',
        },
      ],
    })
    act(() => {
      stream.send(block('turn_completed', 4, { assistant_message_id: 'm2' }))
    })
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
    })
    expect(screen.getByText('Who are the users?')).toBeDefined()
    expect(
      screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Your message' })
        .value,
    ).toBe('')
  })

  it('aborts the request on Stop without showing an error', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(block('message_delta', 2, { text: 'Partial' }))
    })
    await screen.findByText('Partial')
    session = detail({
      turns: [
        {
          id: TURN,
          seq: 1,
          client_turn_id: 'c',
          status: 'cancelled',
          attempt_count: 1,
          error_code: null,
        },
      ],
    })
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    expect(posts[0].init?.signal?.aborted).toBe(true)
    expect(await screen.findByText(/You stopped the answer/)).toBeDefined()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('offers Retry for a retryable error and retries the same turn', async () => {
    const stream = await send('Hello')
    session = detail({
      turns: [
        {
          id: TURN,
          seq: 1,
          client_turn_id: 'c',
          status: 'failed',
          attempt_count: 1,
          error_code: 'stream_interrupted',
        },
      ],
    })
    act(() => {
      // D8: every stream starts with turn_started.
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
      stream.send(
        block('error', 2, {
          code: 'stream_interrupted',
          message: 'The answer was interrupted. Retry the turn.',
          retryable: true,
          user_action: 'retry',
        }),
      )
    })
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      expect.stringContaining('The answer was interrupted.') as string,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns/${TURN}/retry`)
    expect(posts[1].init?.body).toBeUndefined()
  })

  it('shows the mapped text, not the backend message, for a known code', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(
        block('error', 2, {
          code: 'provider_rate_limited',
          message: 'Backend wording that the page does not show.',
          retryable: true,
          user_action: 'wait_and_retry',
        }),
      )
    })
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain(
      'The provider is rate limiting requests. Wait a moment, then retry.',
    )
    expect(alert.textContent).not.toContain('Backend wording')
    expect(screen.getByRole('button', { name: 'Retry' })).toBeDefined()
  })

  it('shows an unknown code with its request ID (REA-88)', async () => {
    postAnswers = [
      new Response(
        JSON.stringify({ error: { code: 'csrf_rejected', message: 'No.' } }),
        {
          status: 403,
          headers: {
            'Content-Type': 'application/json',
            'X-Request-ID': 'req-42',
          },
        },
      ),
    ]
    render(<ChatView sessionId={SESSION} onConfigureKey={() => undefined} />)
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: 'Hello' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Something went wrong (csrf_rejected). Reload the page and try again. ' +
        'If it happens again, report request ID req-42.',
    )
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('offers no Retry for an error that is not retryable, and keeps the text', async () => {
    const stream = await send('My message')
    act(() => {
      stream.send(
        block('error', 2, {
          code: 'content_policy',
          message: 'The provider refused this content.',
          retryable: false,
          user_action: 'edit_input',
        }),
      )
    })
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    const box = screen.getByRole('textbox', { name: 'Your message' })
    expect((box as HTMLTextAreaElement).value).toBe('My message')
    expect(box.hasAttribute('disabled')).toBe(false)
  })

  it('links a configure_key error to the provider settings', async () => {
    const onConfigureKey = vi.fn()
    fetchMock.mockImplementation((input, init) => {
      if ((input as string).endsWith('/state')) {
        return Promise.resolve(jsonResponse(sessionState))
      }
      if (init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse(
            {
              error: {
                code: 'provider_key_missing',
                message: 'No API key is configured for this provider.',
              },
            },
            409,
          ),
        )
      }
      return Promise.resolve(jsonResponse(session))
    })
    render(<ChatView sessionId={SESSION} onConfigureKey={onConfigureKey} />)
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: 'Hi' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      expect.stringContaining('No API key is configured') as string,
    )
    fireEvent.click(
      screen.getByRole('button', { name: 'Open provider settings' }),
    )
    expect(onConfigureKey).toHaveBeenCalled()
  })

  it('does not send an empty or too long message', async () => {
    render(
      <ChatView
        sessionId={SESSION}
        onConfigureKey={() => undefined}
        pollDelayMs={5}
      />,
    )
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    const sendButton = screen.getByRole('button', { name: 'Send' })
    expect(sendButton.hasAttribute('disabled')).toBe(true)
    fireEvent.change(box, { target: { value: '   ' } })
    expect(sendButton.hasAttribute('disabled')).toBe(true)
    fireEvent.change(box, { target: { value: 'x'.repeat(8001) } })
    expect(sendButton.hasAttribute('disabled')).toBe(true)
    fireEvent.change(box, { target: { value: 'x'.repeat(8000) } })
    expect(sendButton.hasAttribute('disabled')).toBe(false)
  })

  it('updates the usage display from usage_updated', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(
        block('usage_updated', 3, {
          call: {
            llm_call_id: 'c1',
            input_tokens: 120,
            output_tokens: null,
            cached_input_tokens: 0,
            reasoning_tokens: null,
            estimated_cost_usd: null,
            ttft_ms: null,
            latency_ms: null,
          },
          session_totals: {
            input_tokens: 120,
            output_tokens: 0,
            cached_input_tokens: 0,
            estimated_cost_usd: 0,
            incomplete: true,
          },
        }),
      )
    })
    expect(await screen.findByText('120 (partial)')).toBeDefined()
    expect(
      screen.getByText('input 120, output unknown, cost unknown'),
    ).toBeDefined()
  })

  // --- Reconciling with the server (REA-86 review) -------------------------------

  describe('canvas flush before a turn (M04 D9, D10)', () => {
    function renderWithCanvas(
      flushCanvas: () => Promise<number>,
      extra: {
        canvasBlockReason?: string | null
        onCanvasOutOfSync?: (version: number | null) => void
      } = {},
    ) {
      render(
        <ChatView
          sessionId={SESSION}
          onConfigureKey={() => undefined}
          pollDelayMs={5}
          flushCanvas={flushCanvas}
          {...extra}
        />,
      )
    }

    async function type(text: string) {
      const box = await screen.findByRole('textbox', { name: 'Your message' })
      fireEvent.change(box, { target: { value: text } })
    }

    function bodyOf(index: number) {
      return JSON.parse(posts[index].init?.body as string) as {
        client_turn_id: string
        content: string
        canvas_version?: number
      }
    }

    function outOfSync() {
      return jsonResponse(
        {
          error: {
            code: 'canvas_out_of_sync',
            message:
              'The canvas changed since it was last saved. Save it and submit again.',
          },
        },
        409,
      )
    }

    function withEtag(response: Response, version: number): Response {
      response.headers.set('ETag', `"${String(version)}"`)
      return response
    }

    it('flushes first and sends the saved version as canvas_version', async () => {
      const flushCanvas = vi.fn(() => Promise.resolve(7))
      renderWithCanvas(flushCanvas)
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
      await waitFor(() => {
        expect(posts).toHaveLength(1)
      })
      expect(bodyOf(0)).toMatchObject({ content: 'Hello', canvas_version: 7 })
      // The flush ran before the turn request.
      const postCall = fetchMock.mock.calls.findIndex(
        ([, init]) => init?.method === 'POST',
      )
      expect(flushCanvas.mock.invocationCallOrder[0]).toBeLessThan(
        fetchMock.mock.invocationCallOrder[postCall],
      )
    })

    it('waits for a slow flush before it sends', async () => {
      let finish!: (version: number) => void
      const flushCanvas = vi.fn(
        () =>
          new Promise<number>((resolve) => {
            finish = resolve
          }),
      )
      renderWithCanvas(flushCanvas)
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
      expect(await screen.findByText('Saving the canvas…')).toBeDefined()
      expect(posts).toHaveLength(0)
      act(() => {
        finish(4)
      })
      await waitFor(() => {
        expect(posts).toHaveLength(1)
      })
      expect(bodyOf(0).canvas_version).toBe(4)
    })

    it('does not send when the flush fails, and says why', async () => {
      const flushCanvas = vi.fn(() =>
        Promise.reject(new FlushError('unavailable')),
      )
      renderWithCanvas(flushCanvas)
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))

      expect((await screen.findByRole('alert')).textContent).toContain(
        'The canvas could not be saved.',
      )
      expect(posts).toHaveLength(0)
      expect(
        screen.getByRole<HTMLTextAreaElement>('textbox', {
          name: 'Your message',
        }).value,
      ).toBe('Hello')
    })

    it('keeps Send disabled with the reason while the canvas blocks it', async () => {
      const flushCanvas = vi.fn(() => Promise.resolve(1))
      renderWithCanvas(flushCanvas, {
        canvasBlockReason: 'Fix the problems on the canvas before you send.',
      })
      await type('Hello')
      expect(
        screen.getByRole<HTMLButtonElement>('button', { name: 'Send' })
          .disabled,
      ).toBe(true)
      expect(
        screen.getByText('Fix the problems on the canvas before you send.'),
      ).toBeDefined()
      expect(flushCanvas).not.toHaveBeenCalled()
    })

    it('on canvas_out_of_sync flushes once and resubmits with the same client_turn_id', async () => {
      const flushCanvas = vi
        .fn<() => Promise<number>>()
        .mockResolvedValueOnce(7)
        .mockResolvedValueOnce(8)
      const onCanvasOutOfSync = vi.fn()
      renderWithCanvas(flushCanvas, { onCanvasOutOfSync })
      postAnswers = [withEtag(outOfSync(), 8)]
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))

      await waitFor(() => {
        expect(posts).toHaveLength(2)
      })
      expect(flushCanvas).toHaveBeenCalledTimes(2)
      expect(bodyOf(1)).toEqual({
        client_turn_id: bodyOf(0).client_turn_id,
        content: 'Hello',
        canvas_version: 8,
      })
      expect(onCanvasOutOfSync).not.toHaveBeenCalled()
      // The resubmit streams normally.
      await waitFor(() => {
        expect(streams).toHaveLength(1)
      })
    })

    it('gives up after the resubmit is out of sync too, and opens the canvas conflict', async () => {
      const flushCanvas = vi.fn(() => Promise.resolve(7))
      const onCanvasOutOfSync = vi.fn()
      renderWithCanvas(flushCanvas, { onCanvasOutOfSync })
      postAnswers = [withEtag(outOfSync(), 9), withEtag(outOfSync(), 9)]
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))

      expect((await screen.findByRole('alert')).textContent).toContain(
        'The canvas changed since it was last saved.',
      )
      expect(posts).toHaveLength(2)
      expect(flushCanvas).toHaveBeenCalledTimes(2)
      expect(onCanvasOutOfSync).toHaveBeenCalledExactlyOnceWith(9)
    })

    it('stops when the flush before the resubmit fails', async () => {
      const flushCanvas = vi
        .fn<() => Promise<number>>()
        .mockResolvedValueOnce(7)
        .mockRejectedValueOnce(new FlushError('conflict'))
      renderWithCanvas(flushCanvas)
      postAnswers = [withEtag(outOfSync(), 9)]
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))

      expect((await screen.findByRole('alert')).textContent).toContain(
        'The canvas was changed somewhere else.',
      )
      expect(posts).toHaveLength(1)
    })

    it('flushes again when an unsent message is sent again', async () => {
      const flushCanvas = vi
        .fn<() => Promise<number>>()
        .mockResolvedValueOnce(7)
        .mockResolvedValueOnce(8)
      renderWithCanvas(flushCanvas)
      dropNextPost = true
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
      await screen.findByRole('alert')

      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
      await waitFor(() => {
        expect(posts).toHaveLength(2)
      })
      expect(bodyOf(1)).toEqual({
        client_turn_id: bodyOf(0).client_turn_id,
        content: 'Hello',
        canvas_version: 8,
      })
    })

    it('a retry of a stored turn does not flush: it reuses the turn’s canvas', async () => {
      const flushCanvas = vi.fn(() => Promise.resolve(7))
      renderWithCanvas(flushCanvas)
      await type('Hello')
      fireEvent.click(screen.getByRole('button', { name: 'Send' }))
      await waitFor(() => {
        expect(streams).toHaveLength(1)
      })
      session = detail({ turns: [turn('failed')] })
      act(() => {
        streams[0].send(
          block('turn_started', 1, { session_id: SESSION, attempt: 1 }),
        )
        streams[0].send(
          block('error', 2, {
            code: 'stream_interrupted',
            message: 'The answer was interrupted. Retry the turn.',
            retryable: true,
            user_action: 'retry',
          }),
        )
      })
      fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
      await waitFor(() => {
        expect(posts).toHaveLength(2)
      })
      expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns/${TURN}/retry`)
      // The same turn: no new client_turn_id, no new canvas_version (REA-88).
      expect(posts[1].init?.body).toBeUndefined()
      expect(flushCanvas).toHaveBeenCalledTimes(1)
    })
  })

  function turn(status: TurnInfo['status'], clientTurnId = 'c'): TurnInfo {
    return {
      id: TURN,
      seq: 1,
      client_turn_id: clientTurnId,
      status,
      attempt_count: 1,
      error_code: status === 'failed' ? 'stream_interrupted' : null,
    }
  }

  function renderChat() {
    render(
      <ChatView
        sessionId={SESSION}
        onConfigureKey={() => undefined}
        pollDelayMs={5}
      />,
    )
  }

  it('after Stop, polls until the stopped turn is no longer running', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(block('message_delta', 2, { text: 'Partial' }))
    })
    await screen.findByText('Partial')
    // The backend writes `cancelled` after the abort; the first reads still see `running`.
    gets = [
      detail({ turns: [turn('running')] }),
      detail({ turns: [turn('running')] }),
    ]
    session = detail({ turns: [turn('cancelled')] })
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeDefined()
    expect(gets).toHaveLength(0)
  })

  it('offers Check again when the turn is still running after polling', async () => {
    const stream = await send('Hello')
    session = detail({ turns: [turn('running')] })
    act(() => {
      stream.close() // the stream ends without a terminal event
    })
    const check = await screen.findByRole('button', { name: 'Check again' })
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    session = detail({ turns: [turn('failed')] })
    fireEvent.click(check)
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeDefined()
  })

  it('Check again after Stop says the answer was stopped, not that the connection was lost', async () => {
    const stream = await send('Hello')
    // Every poll still sees the turn running (cancellation is best effort).
    session = detail({ turns: [turn('running')] })
    act(() => {
      stream.send(block('message_delta', 2, { text: 'Partial' }))
    })
    await screen.findByText('Partial')
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    const check = await screen.findByRole('button', { name: 'Check again' })
    session = detail({ turns: [turn('cancelled')] })
    fireEvent.click(check)
    expect(
      await screen.findByText('You stopped the answer. Retry to ask again.'),
    ).toBeDefined()
    expect(screen.queryByText(/connection was lost/)).toBeNull()
  })

  it('keeps a completed answer on screen when the reload after it fails', async () => {
    const stream = await send('Hello')
    gets = [new TypeError('Failed to fetch')]
    act(() => {
      stream.send(block('message_delta', 2, { text: 'The full answer.' }))
      stream.send(block('turn_completed', 3, { assistant_message_id: 'm2' }))
    })
    await screen.findByRole('alert')
    // Both messages stay in the transcript until a reload succeeds (REA-111).
    const transcript = screen.getByRole('region', { name: 'Transcript' })
    expect(within(transcript).getByText('Hello')).toBeDefined()
    expect(within(transcript).getByText('The full answer.')).toBeDefined()
  })

  async function sendAndDrop(text: string) {
    dropNextPost = true
    renderChat()
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: text } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await screen.findByRole('alert')
    return JSON.parse(posts[0].init?.body as string) as {
      client_turn_id: string
      content: string
    }
  }

  it('resends with the same client_turn_id when the server never got the message', async () => {
    const first = await sendAndDrop('Hello')
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns`)
    expect(JSON.parse(posts[1].init?.body as string)).toEqual(first)
  })

  it('keeps the client_turn_id when Send is pressed again with the same text', async () => {
    const first = await sendAndDrop('Hello')
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    expect(JSON.parse(posts[1].init?.body as string)).toEqual(first)
  })

  it('uses a new client_turn_id once the text was edited', async () => {
    const first = await sendAndDrop('Hello')
    fireEvent.change(screen.getByRole('textbox', { name: 'Your message' }), {
      target: { value: 'Hello again' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    const second = JSON.parse(posts[1].init?.body as string) as typeof first
    expect(second.client_turn_id).not.toBe(first.client_turn_id)
  })

  it('retries the stored turn when the server did get the dropped message', async () => {
    dropNextPost = true
    renderChat()
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: 'Hello' } })
    // The server stored the message (Tx1), then the turn failed there. The
    // GET after the dropped POST must see it, so `session` is set from the
    // POST body as soon as the POST happens.
    fetchMock.mockImplementationOnce((input, init) => {
      posts.push({ url: input as string, init })
      const sent = JSON.parse(init?.body as string) as {
        client_turn_id: string
      }
      session = detail({ turns: [turn('failed', sent.client_turn_id)] })
      return Promise.reject(new TypeError('Failed to fetch'))
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns/${TURN}/retry`)
  })

  it('keeps the chat when reloading the transcript fails, and reloads on request', async () => {
    const stream = await send('Hello')
    gets = [new TypeError('Failed to fetch')]
    session = detail({
      messages: [
        {
          id: 'm1',
          turn_id: TURN,
          role: 'candidate',
          content: 'Hello',
          created_at: '2026-11-30T10:00:01Z',
        },
      ],
    })
    act(() => {
      stream.send(block('turn_completed', 4, { assistant_message_id: 'm2' }))
    })
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      expect.stringContaining('could not be reloaded') as string,
    )
    // The chat is still there.
    expect(screen.getByRole('textbox', { name: 'Your message' })).toBeDefined()
    expect(screen.getByRole('group', { name: 'Usage' })).toBeDefined()
    fireEvent.click(screen.getByRole('button', { name: 'Reload session' }))
    await waitFor(() => {
      expect(screen.queryByRole('alert')).toBeNull()
    })
    expect(screen.getByText('Hello')).toBeDefined()
  })

  it('offers to try again when the first load fails', async () => {
    gets = [new TypeError('Failed to fetch')]
    renderChat()
    fireEvent.click(
      await screen.findByRole('button', { name: 'Reload session' }),
    )
    expect(
      await screen.findByRole('textbox', { name: 'Your message' }),
    ).toBeDefined()
  })

  // POST stored on the server but dropped, then the GET after it fails too:
  // the page keeps the message to resend it (REA-86 second review).
  async function dropPostAndGet(text: string) {
    dropNextPost = true
    renderChat()
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: text } })
    gets = [new TypeError('Failed to fetch')]
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await screen.findByRole('button', { name: 'Reload session' })
    const sent = JSON.parse(posts[0].init?.body as string) as {
      client_turn_id: string
    }
    // The server did store it, and the turn then failed there.
    session = detail({ turns: [turn('failed', sent.client_turn_id)] })
    return sent
  }

  it('a manual reload that finds the kept message switches Retry to the retry endpoint', async () => {
    await dropPostAndGet('Hello')
    fireEvent.click(screen.getByRole('button', { name: 'Reload session' }))
    await waitFor(() => {
      expect(
        screen.queryByRole('button', { name: 'Reload session' }),
      ).toBeNull()
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns/${TURN}/retry`)
  })

  it('recovers from turn_retry_required by retrying the stored turn', async () => {
    await dropPostAndGet('Hello')
    // Retry resends the kept message; the server says the turn needs /retry.
    postAnswers = [
      jsonResponse(
        {
          error: {
            code: 'turn_retry_required',
            message: 'This turn failed. Retry it instead.',
          },
        },
        409,
      ),
    ]
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts).toHaveLength(2)
    })
    expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns`)
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts).toHaveLength(3)
    })
    expect(posts[2].url).toBe(`/api/sessions/${SESSION}/turns/${TURN}/retry`)
  })

  it('a manual reload that finds the kept message completed clears it', async () => {
    const sent = await dropPostAndGet('Hello')
    session = detail({ turns: [turn('completed', sent.client_turn_id)] })
    fireEvent.click(screen.getByRole('button', { name: 'Reload session' }))
    await waitFor(() => {
      expect(screen.queryByRole('alert')).toBeNull()
    })
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    expect(
      screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Your message' })
        .value,
    ).toBe('')
  })

  it('renders assistant messages as safe Markdown and candidate messages as plain text', async () => {
    session = detail({
      messages: [
        {
          id: 'm1',
          turn_id: TURN,
          role: 'candidate',
          content: '**not bold** <b>raw</b>',
          created_at: '2026-11-30T10:00:01Z',
        },
        {
          id: 'm2',
          turn_id: TURN,
          role: 'assistant',
          content: '**Scale** first. <img src="https://evil.example/p.png">',
          created_at: '2026-11-30T10:00:02Z',
        },
      ],
    })
    render(<ChatView sessionId={SESSION} onConfigureKey={() => undefined} />)
    const transcript = await screen.findByRole('region', { name: 'Transcript' })
    const [candidate, assistant] = within(transcript).getAllByRole('article')

    // The candidate's text is shown exactly as typed.
    expect(candidate.querySelector('strong, b')).toBeNull()
    expect(candidate.textContent).toContain('**not bold** <b>raw</b>')

    expect(assistant.querySelector('strong')?.textContent).toBe('Scale')
    expect(assistant.querySelector('img')).toBeNull()
    expect(assistant.textContent).not.toContain('<img')
  })

  it('keeps hostile model text inert in the transcript (REA-99)', async () => {
    session = detail({
      messages: [
        {
          id: 'm1',
          turn_id: TURN,
          role: 'assistant',
          content: HOSTILE_MARKDOWN,
          created_at: '2026-11-30T10:00:02Z',
        },
      ],
    })
    render(<ChatView sessionId={SESSION} onConfigureKey={() => undefined} />)
    const transcript = await screen.findByRole('region', { name: 'Transcript' })
    const [assistant] = within(transcript).getAllByRole('article')
    expect(assistant.textContent).toContain('Intro')
    expectInert(transcript)
  })

  it('renders the streamed answer as safe Markdown', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
      stream.send(
        block('message_delta', 2, {
          text: 'Think about **reads** ![x](https://evil.example/p.png)',
        }),
      )
    })
    const answer = await screen.findByText('reads')
    expect(answer.tagName).toBe('STRONG')
    expect(document.querySelector('img')).toBeNull()
  })

  // --- M02: committed phase, processing status, lifecycle (REA-38) ----------

  function currentStep(): string | null {
    const nav = screen.getByRole('navigation', { name: 'Interview phases' })
    const current = within(nav)
      .getAllByRole('listitem')
      .find((item) => item.getAttribute('aria-current') === 'step')
    return current?.textContent ?? null
  }

  function postBody(index: number): unknown {
    return JSON.parse(posts[index].init?.body as string)
  }

  function conflict(code: string, message = 'The session changed.') {
    return jsonResponse({ error: { code, message } }, 409)
  }

  function stateReads(): number {
    return getUrls.filter((url) => url.endsWith('/state')).length
  }

  async function enabledButton(name: string) {
    const button = await screen.findByRole<HTMLButtonElement>('button', {
      name,
    })
    await waitFor(() => {
      expect(button.disabled).toBe(false)
    })
    return button
  }

  it('shows the committed phase from GET /state', async () => {
    sessionState = stateView({}, 'capacity_estimation')
    renderChat()
    await waitFor(() => {
      expect(currentStep()).toContain('Capacity estimation')
    })
    expect(getUrls).toContain(`/api/sessions/${SESSION}/state`)
  })

  it('shows Thinking… on decision_started, then the streamed text', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
    })
    expect(screen.queryByText('Thinking…')).toBeNull()
    act(() => {
      stream.send(block('decision_started', 2, {}))
    })
    expect(await screen.findByText('Thinking…')).toBeDefined()
    act(() => {
      stream.send(block('response_started', 3, {}))
    })
    await waitFor(() => {
      expect(screen.queryByText('Thinking…')).toBeNull()
    })
    act(() => {
      stream.send(block('message_delta', 4, { text: 'Who are the users?' }))
    })
    expect(await screen.findByText('Who are the users?')).toBeDefined()
  })

  it('moves the stepper only when session_state arrives', async () => {
    const stream = await send('Let us move on')
    await waitFor(() => {
      expect(currentStep()).toContain('Problem introduction')
    })
    act(() => {
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
      stream.send(block('decision_started', 2, {}))
      stream.send(block('response_started', 3, {}))
      stream.send(block('message_delta', 4, { text: 'Now the requirements.' }))
      stream.send(
        block('phase_changed', 5, {
          from: 'problem_introduction',
          to: 'requirements_clarification',
          exit_reason: 'candidate_request',
          unmet_count: 1,
        }),
      )
    })
    // phase_changed shows a short notice, but the stepper waits for the state.
    expect(
      await screen.findByText('Moved on to Requirements clarification.'),
    ).toBeDefined()
    expect(currentStep()).toContain('Problem introduction')

    const next = stateView({ state_version: 2 }, 'requirements_clarification')
    sessionState = next
    act(() => {
      stream.send(block('session_state', 6, next))
    })
    await waitFor(() => {
      expect(currentStep()).toContain('Requirements clarification')
    })
    act(() => {
      stream.send(
        block('turn_completed', 7, {
          assistant_message_id: 'm2',
          state_version: 2,
        }),
      )
    })
    await screen.findByRole('button', { name: 'Send' })
    expect(currentStep()).toContain('Requirements clarification')
  })

  it('disables Pause and Finish while a turn runs', async () => {
    const stream = await send('Hello')
    expect(
      screen.getByRole<HTMLButtonElement>('button', { name: 'Pause' }).disabled,
    ).toBe(true)
    expect(
      screen.getByRole<HTMLButtonElement>('button', {
        name: 'Finish interview',
      }).disabled,
    ).toBe(true)
    act(() => {
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
      stream.send(block('session_state', 2, stateView({ state_version: 2 })))
      stream.send(
        block('turn_completed', 3, {
          assistant_message_id: 'm2',
          state_version: 2,
        }),
      )
    })
    await enabledButton('Pause')
    await enabledButton('Finish interview')
  })

  it('disables the controls while the stored latest turn is still running', async () => {
    session = detail({ turns: [turn('running')] })
    renderChat()
    await screen.findByRole('textbox', { name: 'Your message' })
    await waitFor(() => {
      expect(currentStep()).toContain('Problem introduction')
    })
    expect(
      screen.getByRole<HTMLButtonElement>('button', { name: 'Pause' }).disabled,
    ).toBe(true)
    expect(
      screen.getByRole<HTMLButtonElement>('button', {
        name: 'Finish interview',
      }).disabled,
    ).toBe(true)
  })

  it('pauses with the expected state_version, then resumes', async () => {
    sessionState = stateView({ state_version: 3 })
    renderChat()
    const pause = await enabledButton('Pause')
    postAnswers = [
      jsonResponse(stateView({ status: 'paused', state_version: 4 })),
    ]
    fireEvent.click(pause)
    const resume = await enabledButton('Resume')
    expect(posts[0].url).toBe(`/api/sessions/${SESSION}/pause`)
    expect(postBody(0)).toEqual({ expected_state_version: 3 })
    expect(posts[0].init?.headers).toMatchObject({ 'X-App-Request': '1' })
    // A paused session takes no turns: the composer is off.
    expect(
      screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Your message' })
        .disabled,
    ).toBe(true)
    expect(screen.getByText(/The interview is paused/)).toBeDefined()

    postAnswers = [jsonResponse(stateView({ state_version: 5 }))]
    fireEvent.click(resume)
    await enabledButton('Pause')
    expect(posts[1].url).toBe(`/api/sessions/${SESSION}/resume`)
    expect(postBody(1)).toEqual({ expected_state_version: 4 })
    expect(
      screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Your message' })
        .disabled,
    ).toBe(false)
  })

  it('on 409 state_conflict reloads the state and asks to try again', async () => {
    renderChat()
    const pause = await enabledButton('Pause')
    const readsBefore = stateReads()
    postAnswers = [conflict('state_conflict')]
    sessionState = stateView({ state_version: 7 })
    fireEvent.click(pause)
    expect(
      await screen.findByText(/The session changed in the meantime/),
    ).toBeDefined()
    expect(stateReads()).toBe(readsBefore + 1)
    // Nothing moved optimistically: still active, Pause offered again.
    await enabledButton('Pause')
    postAnswers = [
      jsonResponse(stateView({ status: 'paused', state_version: 8 })),
    ]
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
    await screen.findByRole('button', { name: 'Resume' })
    expect(postBody(1)).toEqual({ expected_state_version: 7 })
    expect(screen.queryByText(/The session changed in the meantime/)).toBeNull()
  })

  it('on another 409 shows its message and reloads the state', async () => {
    renderChat()
    const pause = await enabledButton('Pause')
    const readsBefore = stateReads()
    postAnswers = [
      conflict('turn_in_progress', 'A turn of this session is still running.'),
    ]
    fireEvent.click(pause)
    expect(
      await screen.findByText('A turn of this session is still running.'),
    ).toBeDefined()
    expect(stateReads()).toBe(readsBefore + 1)
  })

  it('finishes only after confirmation, with confirm: true', async () => {
    renderChat()
    const finish = await enabledButton('Finish interview')
    fireEvent.click(finish)
    const dialog = screen.getByRole('dialog', {
      name: 'Finish the interview?',
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Keep going' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(posts).toHaveLength(0)

    fireEvent.click(finish)
    postAnswers = [
      jsonResponse({
        ...stateView({ status: 'completed', state_version: 2 }),
        completion_kind: 'early_finish',
        current_phase: 'completed',
        phases: stateView().phases.map((p, i) =>
          i === 0 ? { ...p, state: 'done', exit_reason: 'early_finish' } : p,
        ),
        phase_turn_limit: null,
        soft_target_s: null,
      }),
    ]
    fireEvent.click(
      within(
        screen.getByRole('dialog', { name: 'Finish the interview?' }),
      ).getByRole('button', { name: 'Finish now' }),
    )
    expect(
      await screen.findByRole('heading', { name: 'Interview completed' }),
    ).toBeDefined()
    expect(posts[0].url).toBe(`/api/sessions/${SESSION}/finish`)
    expect(postBody(0)).toEqual({ expected_state_version: 1, confirm: true })
    expect(screen.queryByRole('textbox', { name: 'Your message' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull()
  })

  it('reports the session status to its parent, also after a finish (REA-55)', async () => {
    const onStatusChange = vi.fn<(status: string | null) => void>()
    render(
      <ChatView
        sessionId={SESSION}
        onConfigureKey={() => undefined}
        onStatusChange={onStatusChange}
      />,
    )
    await waitFor(() => {
      expect(onStatusChange).toHaveBeenLastCalledWith('active')
    })

    const finish = await enabledButton('Finish interview')
    fireEvent.click(finish)
    postAnswers = [
      jsonResponse({
        ...stateView({ status: 'completed', state_version: 2 }),
        completion_kind: 'early_finish',
        current_phase: 'completed',
      }),
    ]
    fireEvent.click(
      within(
        screen.getByRole('dialog', { name: 'Finish the interview?' }),
      ).getByRole('button', { name: 'Finish now' }),
    )
    await waitFor(() => {
      expect(onStatusChange).toHaveBeenLastCalledWith('completed')
    })
  })

  it('shows how a completed interview ended, never as a score', async () => {
    sessionState = {
      ...stateView({ status: 'completed', state_version: 9 }),
      completion_kind: 'early_finish',
      current_phase: 'completed',
      phases: stateView({}, 'capacity_estimation').phases.map((p) =>
        p.state === 'current'
          ? { ...p, state: 'done', exit_reason: 'early_finish' }
          : p.id === 'requirements_clarification'
            ? { ...p, exit_reason: 'turn_limit' }
            : p,
      ),
    }
    renderChat()
    const summary = await screen.findByRole('region', {
      name: 'Interview completed',
    })
    expect(summary.textContent).toContain('You finished the interview early.')
    expect(summary.textContent).toContain('is not a score')
    const rows = within(summary)
      .getAllByRole('listitem')
      .map((row) => row.textContent)
    expect(rows).toEqual([
      'Problem introduction: moved on at your request',
      'Requirements clarification: the phase turn limit was reached',
      'Capacity estimation: ended by Finish',
      'High-level design: not reached',
      'Deep dive: not reached',
      'Trade-offs and wrap-up: not reached',
    ])
  })

  it('says a full completion reached the end', async () => {
    sessionState = {
      ...stateView({ status: 'completed' }),
      completion_kind: 'full',
      current_phase: 'completed',
      phases: stateView().phases.map((p) => ({
        ...p,
        state: 'done',
        exit_reason: 'coverage_met',
      })),
    }
    renderChat()
    const summary = await screen.findByRole('region', {
      name: 'Interview completed',
    })
    expect(summary.textContent).toContain('You reached the end')
    expect(summary.textContent).toContain(
      'Problem introduction: its checklist was covered',
    )
  })

  it('offers the report request in the completed view, and sends it only on a click', async () => {
    // REA-73 replaces the M02 placeholder: finishing still requests nothing (D2).
    sessionState = {
      ...stateView({ status: 'completed' }),
      completion_kind: 'early_finish',
      current_phase: 'completed',
    }
    postAnswers.push(
      jsonResponse({ job: { id: 'j1', status: 'pending' } }, 202),
    )
    const onOpenReport = vi.fn()
    render(
      <ChatView
        sessionId={SESSION}
        onConfigureKey={() => undefined}
        onOpenReport={onOpenReport}
        pollDelayMs={5}
      />,
    )
    const report = await screen.findByRole<HTMLButtonElement>('button', {
      name: 'Request report',
    })
    await waitFor(() => {
      expect(report.disabled).toBe(false)
    })
    expect(posts).toEqual([])
    fireEvent.click(report)
    await waitFor(() => {
      expect(onOpenReport).toHaveBeenCalledTimes(1)
    })
    expect(posts.map((p) => p.url)).toEqual([
      `/api/sessions/${SESSION}/report-jobs`,
    ])
    expect(
      (posts[0].init?.headers as Record<string, string>)['X-App-Request'],
    ).toBe('1')
  })

  it('shows a gentle notice past the soft target and keeps input open', async () => {
    sessionState = stateView({ over_soft_target: true, active_elapsed_s: 400 })
    renderChat()
    expect(await screen.findByText(/past its suggested time/)).toBeDefined()
    expect(
      screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Your message' })
        .disabled,
    ).toBe(false)
  })

  it('reloads the state when a turn is refused because the session was paused', async () => {
    renderChat()
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    postAnswers = [conflict('session_paused', 'This session is paused.')]
    sessionState = stateView({ status: 'paused', state_version: 2 })
    fireEvent.change(box, { target: { value: 'Hello' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    // The mapped text (REA-88), not the backend's message.
    expect(
      await screen.findByText(
        'The interview is paused. Resume it to continue.',
      ),
    ).toBeDefined()
    expect(screen.queryByText('This session is paused.')).toBeNull()
    expect(await screen.findByRole('button', { name: 'Resume' })).toBeDefined()
  })

  it('offers Retry after decision_invalid', async () => {
    const stream = await send('Hello')
    session = detail({
      turns: [{ ...turn('failed'), error_code: 'decision_invalid' }],
    })
    act(() => {
      stream.send(block('turn_started', 1, { session_id: SESSION, attempt: 1 }))
      stream.send(block('decision_started', 2, {}))
      stream.send(
        block('error', 3, {
          code: 'decision_invalid',
          message:
            "The interviewer's decision could not be read. Retry the turn.",
          retryable: true,
          user_action: 'retry',
        }),
      )
    })
    expect(await screen.findByText(/decision could not be read/)).toBeDefined()
    expect(screen.queryByText('Thinking…')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(posts[1].url).toBe(`/api/sessions/${SESSION}/turns/${TURN}/retry`)
    })
  })

  it('hides Retry while the session is paused', async () => {
    const stream = await send('Hello')
    act(() => {
      stream.send(block('message_delta', 2, { text: 'Partial' }))
    })
    await screen.findByText('Partial')
    session = detail({ turns: [turn('cancelled')] })
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeDefined()
    postAnswers = [
      jsonResponse(stateView({ status: 'paused', state_version: 2 })),
    ]
    fireEvent.click(await enabledButton('Pause'))
    await screen.findByRole('button', { name: 'Resume' })
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('keeps an outdated session readable without the interview controls', async () => {
    // A session stored before M02 (snapshot version 1): its state answers 409
    // session_outdated, but its transcript stays readable (D12 amendment).
    fetchMock.mockImplementation((input) => {
      if ((input as string).endsWith('/state')) {
        return Promise.resolve(
          conflict(
            'session_outdated',
            'This session was created by an older version.',
          ),
        )
      }
      return Promise.resolve(
        jsonResponse(
          detail({
            messages: [
              {
                id: 'm1',
                turn_id: TURN,
                role: 'candidate',
                content: 'An old message',
                created_at: '2026-11-30T10:00:01Z',
              },
            ],
          }),
        ),
      )
    })
    renderChat()
    expect(await screen.findByText('An old message')).toBeDefined()
    // The mapped text (REA-88), not the backend's message.
    expect(
      screen.getByText(
        'This session was created by an older version and cannot continue. ' +
          'Start a new session.',
      ),
    ).toBeDefined()
    expect(
      screen.queryByRole('navigation', { name: 'Interview phases' }),
    ).toBeNull()
    expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull()
    expect(screen.queryByRole('textbox', { name: 'Your message' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reload session' })).toBeNull()
  })

  // --- Polling the state while idle (REA-38 review) --------------------------

  function renderPolling() {
    render(
      <ChatView
        sessionId={SESSION}
        onConfigureKey={() => undefined}
        pollDelayMs={5}
        statePollMs={20}
      />,
    )
  }

  function wait(ms: number): Promise<void> {
    return act(() => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  }

  it('polls the state while active and idle, so a passed soft target shows', async () => {
    renderPolling()
    await screen.findByRole('textbox', { name: 'Your message' })
    expect(screen.queryByText(/past its suggested time/)).toBeNull()
    sessionState = stateView({ over_soft_target: true, active_elapsed_s: 200 })
    expect(await screen.findByText(/past its suggested time/)).toBeDefined()
    expect(stateReads()).toBeGreaterThan(1)
  })

  it('does not poll a paused or completed session', async () => {
    for (const status of ['paused', 'completed'] as const) {
      sessionState = stateView({ status })
      getUrls = []
      renderPolling()
      await screen.findByRole('navigation', { name: 'Interview phases' })
      await wait(120)
      expect(stateReads()).toBe(1)
      cleanup()
    }
  })

  it('does not poll while a turn runs, and polls again after it', async () => {
    renderPolling()
    const box = await screen.findByRole('textbox', { name: 'Your message' })
    fireEvent.change(box, { target: { value: 'Hello' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(streams).toHaveLength(1)
    })
    const during = stateReads()
    await wait(120)
    expect(stateReads()).toBe(during)
    act(() => {
      streams[0].send(
        block('turn_started', 1, { session_id: SESSION, attempt: 1 }),
      )
      streams[0].send(
        block('session_state', 2, stateView({ state_version: 2 })),
      )
      streams[0].send(
        block('turn_completed', 3, {
          assistant_message_id: 'm2',
          state_version: 2,
        }),
      )
    })
    await screen.findByRole('button', { name: 'Send' })
    await waitFor(() => {
      expect(stateReads()).toBeGreaterThan(during)
    })
  })

  it('drops a poll answer that is older than a newer state', async () => {
    // The first state read answers at once; every later one (a poll) waits
    // until the test releases it. Like a real server, a poll answers with the
    // state at the time it was asked: active before the pause, paused after.
    const paused = stateView({ status: 'paused', state_version: 2 })
    let serverState = stateView()
    let reads = 0
    const held: { resolve: (r: Response) => void; answer: SessionStateView }[] =
      []
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      if (init?.method === 'POST') {
        posts.push({ url, init })
        serverState = paused
        return Promise.resolve(jsonResponse(paused))
      }
      if (url.endsWith('/state')) {
        reads += 1
        if (reads === 1) return Promise.resolve(jsonResponse(serverState))
        const answer = serverState
        return new Promise<Response>((resolve) => {
          held.push({ resolve, answer })
        })
      }
      return Promise.resolve(jsonResponse(session))
    })
    renderPolling()
    const pause = await enabledButton('Pause')
    await waitFor(() => {
      expect(held.length).toBeGreaterThan(0)
    })
    fireEvent.click(pause)
    await screen.findByRole('button', { name: 'Resume' })
    // At least one poll was asked before the pause; its (active) answer
    // must not win.
    expect(held.some((poll) => poll.answer.status === 'active')).toBe(true)
    await act(async () => {
      // Newest first: answers can arrive out of order, so the oldest (stale)
      // one comes last and would win without the guard.
      for (const poll of held.toReversed()) {
        poll.resolve(jsonResponse(poll.answer))
      }
      await Promise.resolve()
    })
    await wait(50)
    expect(screen.getByRole('button', { name: 'Resume' })).toBeDefined()
  })

  it('keeps quiet when a poll fails, and the next poll still works', async () => {
    renderPolling()
    await screen.findByRole('textbox', { name: 'Your message' })
    stateGets = [new TypeError('Failed to fetch')]
    sessionState = stateView({ over_soft_target: true })
    expect(await screen.findByText(/past its suggested time/)).toBeDefined()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  // --- Check again also reloads the state (REA-38 review) --------------------

  async function lostWhileRunning() {
    const stream = await send('Let us move on')
    session = detail({ turns: [turn('running')] })
    act(() => {
      stream.close() // the stream ends without a terminal event
    })
    return screen.findByRole('button', { name: 'Check again' })
  }

  const lateAnswer = [
    {
      id: 'm1',
      turn_id: TURN,
      role: 'candidate' as const,
      content: 'Let us move on',
      created_at: '2026-11-30T10:00:01Z',
    },
    {
      id: 'm2',
      turn_id: TURN,
      role: 'assistant' as const,
      content: 'Now the requirements.',
      created_at: '2026-11-30T10:00:02Z',
    },
  ]

  it('Check again shows the phase of a turn that completed late', async () => {
    const check = await lostWhileRunning()
    expect(currentStep()).toContain('Problem introduction')
    // Meanwhile the turn committed and moved the session on.
    session = detail({ turns: [turn('completed')], messages: lateAnswer })
    sessionState = stateView({ state_version: 2 }, 'requirements_clarification')
    const readsBefore = stateReads()
    fireEvent.click(check)
    expect(await screen.findByText('Now the requirements.')).toBeDefined()
    await waitFor(() => {
      expect(currentStep()).toContain('Requirements clarification')
    })
    expect(stateReads()).toBe(readsBefore + 1)
    expect(screen.queryByRole('button', { name: 'Check again' })).toBeNull()
  })

  it('Check again shows the completed view when the late turn ended the interview', async () => {
    const check = await lostWhileRunning()
    session = detail({ turns: [turn('completed')], messages: lateAnswer })
    sessionState = {
      ...stateView({ status: 'completed', state_version: 2 }),
      completion_kind: 'full',
      current_phase: 'completed',
      phases: stateView().phases.map((p) => ({
        ...p,
        state: 'done',
        exit_reason: 'turn_limit',
      })),
    }
    fireEvent.click(check)
    expect(
      await screen.findByRole('region', { name: 'Interview completed' }),
    ).toBeDefined()
    expect(screen.queryByRole('textbox', { name: 'Your message' })).toBeNull()
  })
})

// M07 D5, D7 (REA-77): the session header names what runs unverified.
describe('ChatView capability warnings', () => {
  function serve(warnings: string[] | undefined) {
    const loaded = detail()
    const session =
      warnings === undefined
        ? loaded.session
        : { ...loaded.session, capability_warnings: warnings }
    fetchMock.mockImplementation((input) => {
      const url = input as string
      if (url.endsWith('/state')) {
        return Promise.resolve(jsonResponse(stateView()))
      }
      return Promise.resolve(jsonResponse({ ...loaded, session }))
    })
  }

  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
    cleanup()
  })

  it('shows the stored warnings in the session header', async () => {
    serve(['Fast (gpt-5.4-mini): structured output unverified.'])
    render(<ChatView sessionId={SESSION} onConfigureKey={() => undefined} />)
    const note = await screen.findByRole('note', {
      name: 'Model capability warnings',
    })
    expect(
      within(note).getByText(
        'Fast (gpt-5.4-mini): structured output unverified.',
      ),
    ).toBeDefined()
  })

  it('shows nothing when there is no warning or no snapshot', async () => {
    for (const warnings of [[], undefined]) {
      serve(warnings)
      render(<ChatView sessionId={SESSION} onConfigureKey={() => undefined} />)
      await screen.findByRole('textbox', { name: 'Your message' })
      expect(
        screen.queryByRole('note', { name: 'Model capability warnings' }),
      ).toBeNull()
      cleanup()
    }
  })
})
