import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  type TurnEvent,
  SseParser,
  isTerminal,
  parseTurnEvent,
  streamTurn,
} from './sse'
import { ApiError } from './http'

const TURN = '6f1d2b1c-0000-4000-8000-000000000001'

function envelope(type: string, seq: number, data: unknown): string {
  return JSON.stringify({ type, seq, turn_id: TURN, data })
}

function sseBlock(type: string, seq: number, data: unknown): string {
  return `event: ${type}\nid: ${String(seq)}\ndata: ${envelope(type, seq, data)}\n\n`
}

describe('SseParser', () => {
  it('parses one complete message', () => {
    const parser = new SseParser()
    expect(parser.feed('event: ping\nid: 1\ndata: hello\n\n')).toEqual([
      { event: 'ping', id: '1', data: 'hello' },
    ])
  })

  it('buffers a message split across chunks, even inside a field', () => {
    const parser = new SseParser()
    const text = 'event: message_delta\ndata: {"a": 1}\n\n'
    const messages = []
    for (const char of text) messages.push(...parser.feed(char))
    expect(messages).toEqual([
      { event: 'message_delta', id: undefined, data: '{"a": 1}' },
    ])
  })

  it('joins multi-line data with newlines', () => {
    const parser = new SseParser()
    expect(parser.feed('data: one\ndata: two\ndata:three\n\n')).toEqual([
      { event: 'message', id: undefined, data: 'one\ntwo\nthree' },
    ])
  })

  it('accepts CRLF and CR line endings, also split between chunks', () => {
    const parser = new SseParser()
    expect(parser.feed('data: a\r')).toEqual([])
    // A CR alone ends a line; a CR at the very end waits (it may start a CRLF).
    expect(parser.feed('\n\r\ndata: b\r\r\n')).toEqual([
      { event: 'message', id: undefined, data: 'a' },
      { event: 'message', id: undefined, data: 'b' },
    ])
  })

  it('ignores keep-alive comments and unknown fields', () => {
    const parser = new SseParser()
    expect(parser.feed(': ping\n\n')).toEqual([])
    expect(parser.feed('retry: 10\nfoo: bar\ndata: x\n\n')).toEqual([
      { event: 'message', id: undefined, data: 'x' },
    ])
  })

  it('does not dispatch a message that has no blank line yet', () => {
    const parser = new SseParser()
    expect(parser.feed('data: half')).toEqual([])
    expect(parser.feed('\n')).toEqual([])
    expect(parser.feed('\n')).toEqual([
      { event: 'message', id: undefined, data: 'half' },
    ])
  })
})

describe('parseTurnEvent', () => {
  it('returns the typed D8 envelope', () => {
    const event = parseTurnEvent({
      event: 'message_delta',
      id: '2',
      data: envelope('message_delta', 2, { text: 'Hi' }),
    })
    expect(event).toEqual({
      type: 'message_delta',
      seq: 2,
      turn_id: TURN,
      data: { text: 'Hi' },
    })
  })

  it('ignores unknown event types', () => {
    // A type a newer backend might add (M05 tools, for example).
    expect(
      parseTurnEvent({
        event: 'tool_called',
        id: '3',
        data: envelope('tool_called', 3, {}),
      }),
    ).toBeNull()
  })

  it.each([
    ['decision_started', {}],
    ['response_started', {}],
    [
      'phase_changed',
      {
        from: 'problem_introduction',
        to: 'requirements_clarification',
        exit_reason: 'candidate_request',
        unmet_count: 1,
      },
    ],
    ['session_state', { status: 'active', state_version: 2 }],
  ])('parses the M02 event %s (D11)', (type, data) => {
    expect(
      parseTurnEvent({ event: type, id: '2', data: envelope(type, 2, data) }),
    ).toEqual({ type, seq: 2, turn_id: expect.any(String) as string, data })
  })

  it('throws on a body that is not a D8 envelope', () => {
    expect(() =>
      parseTurnEvent({ event: 'message_delta', id: '1', data: 'not json' }),
    ).toThrow(ApiError)
    expect(() =>
      parseTurnEvent({
        event: 'message_delta',
        id: '1',
        data: JSON.stringify({ type: 'message_delta' }),
      }),
    ).toThrow(ApiError)
  })

  it('detects terminal events', () => {
    const completed = {
      type: 'turn_completed',
      seq: 9,
      turn_id: TURN,
      data: { assistant_message_id: TURN },
    } as TurnEvent
    const delta = {
      type: 'message_delta',
      seq: 2,
      turn_id: TURN,
      data: { text: 'x' },
    } as TurnEvent
    expect(isTerminal(completed)).toBe(true)
    expect(isTerminal(delta)).toBe(false)
  })
})

// --- streamTurn ---------------------------------------------------------------

function streamResponse(chunks: string[]): Response {
  const encoder = new TextEncoder()
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk))
      controller.close()
    },
  })
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

describe('streamTurn', () => {
  const fetchMock = vi.fn<typeof fetch>()

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('posts JSON with the CSRF header and reports events in order', async () => {
    vi.stubGlobal('fetch', fetchMock)
    const full =
      sseBlock('turn_started', 1, { session_id: TURN, attempt: 1 }) +
      ': keep-alive\n\n' +
      sseBlock('message_delta', 2, { text: 'Hel' }) +
      sseBlock('message_delta', 3, { text: 'lo' }) +
      sseBlock('turn_completed', 4, { assistant_message_id: TURN })
    // Split in the middle of the second event.
    fetchMock.mockResolvedValue(
      streamResponse([full.slice(0, 90), full.slice(90)]),
    )

    const seen: string[] = []
    const outcome = await streamTurn(
      '/api/sessions/s/turns',
      { content: 'hi' },
      {
        signal: new AbortController().signal,
        onEvent: (event) => seen.push(event.type),
      },
    )

    expect(outcome).toEqual({ kind: 'completed' })
    expect(seen).toEqual([
      'turn_started',
      'message_delta',
      'message_delta',
      'turn_completed',
    ])
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/sessions/s/turns')
    expect(init?.method).toBe('POST')
    expect(init?.headers).toMatchObject({
      'X-App-Request': '1',
      'Content-Type': 'application/json',
    })
    expect(init?.body).toBe(JSON.stringify({ content: 'hi' }))
  })

  it('returns the error event data', async () => {
    vi.stubGlobal('fetch', fetchMock)
    const data = {
      code: 'stream_interrupted',
      message: 'The answer was interrupted. Retry the turn.',
      retryable: true,
      user_action: 'retry',
    }
    fetchMock.mockResolvedValue(streamResponse([sseBlock('error', 2, data)]))
    const outcome = await streamTurn('/x', null, {
      signal: new AbortController().signal,
      onEvent: () => undefined,
    })
    expect(outcome).toEqual({ kind: 'error', error: data })
  })

  it('reports a stream that ends without a terminal event', async () => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockResolvedValue(
      streamResponse([sseBlock('message_delta', 2, { text: 'Hi' })]),
    )
    const outcome = await streamTurn('/x', null, {
      signal: new AbortController().signal,
      onEvent: () => undefined,
    })
    expect(outcome).toEqual({ kind: 'disconnected' })
  })

  it('turns an abort into a stop, not an error', async () => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockRejectedValue(new DOMException('aborted', 'AbortError'))
    const controller = new AbortController()
    controller.abort()
    const outcome = await streamTurn('/x', null, {
      signal: controller.signal,
      onEvent: () => undefined,
    })
    expect(outcome).toEqual({ kind: 'aborted' })
  })

  it('throws the JSON refusal sent before the stream', async () => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          error: { code: 'turn_in_progress', message: 'A turn is running.' },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    const error = await streamTurn('/x', null, {
      signal: new AbortController().signal,
      onEvent: () => undefined,
    }).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 409,
      code: 'turn_in_progress',
      message: 'A turn is running.',
    })
  })

  it('keeps the request ID of an error event (REA-88)', async () => {
    vi.stubGlobal('fetch', fetchMock)
    const data = {
      code: 'brand_new_code',
      message: 'From a newer backend.',
      retryable: false,
      user_action: 'none',
    }
    const response = streamResponse([sseBlock('error', 2, data)])
    response.headers.set('X-Request-ID', 'req-stream-1')
    fetchMock.mockResolvedValue(response)
    const outcome = await streamTurn('/x', null, {
      signal: new AbortController().signal,
      onEvent: () => undefined,
    })
    expect(outcome).toEqual({
      kind: 'error',
      error: data,
      requestId: 'req-stream-1',
    })
  })

  it('keeps the request ID of a refusal (REA-88)', async () => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({ error: { code: 'csrf_rejected', message: 'No.' } }),
        {
          status: 403,
          headers: {
            'Content-Type': 'application/json',
            'X-Request-ID': 'req-refusal-1',
          },
        },
      ),
    )
    const error = await streamTurn('/x', null, {
      signal: new AbortController().signal,
      onEvent: () => undefined,
    }).catch((e: unknown) => e)
    expect(error).toMatchObject({
      code: 'csrf_rejected',
      requestId: 'req-refusal-1',
    })
  })
})
