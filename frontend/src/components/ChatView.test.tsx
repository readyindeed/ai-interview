import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SessionDetail, TurnInfo } from '../api/interview'
import ChatView from './ChatView'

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
  // Answers for the next GETs, in order; then `session`. An Error rejects.
  let gets: (SessionDetail | Error)[]
  // The next POST fails before any response (the connection dropped).
  let dropNextPost: boolean
  // Answers for the next POSTs, in order, before any stream is opened.
  let postAnswers: Response[]

  beforeEach(() => {
    streams = []
    posts = []
    gets = []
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
    fetchMock.mockImplementation((_input, init) => {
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
})
