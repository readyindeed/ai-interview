import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  fetchJson,
  getHealth,
  getReadiness,
  REQUEST_TIMEOUT_MS,
  sendJson,
} from './http'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** A fetch that never answers on its own; it only rejects when aborted. */
function hangingFetch(_input: RequestInfo | URL, init?: RequestInit) {
  return new Promise<Response>((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => {
      reject(new DOMException('The operation was aborted.', 'AbortError'))
    })
  })
}

describe('fetchJson', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('returns the parsed body of a 2xx response', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok' }))

    await expect(fetchJson('/api/health')).resolves.toEqual({ status: 'ok' })
  })

  it('requests the relative path as given, with an abort signal', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok' }))

    await fetchJson('/api/health')

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [input, init] = fetchMock.mock.calls[0] ?? []
    expect(input).toBe('/api/health')
    expect(init?.signal).toBeInstanceOf(AbortSignal)
  })

  it('throws an http ApiError with the status for a non-2xx response', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'not_ready' }, 503))

    const error = await fetchJson('/api/ready').catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ kind: 'http', status: 503 })
  })

  it('throws a network ApiError when fetch rejects', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))

    const error = await fetchJson('/api/health').catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ kind: 'network' })
  })

  it('throws an invalid_response ApiError when the body is not JSON', async () => {
    fetchMock.mockResolvedValue(new Response('<html></html>', { status: 200 }))

    const error = await fetchJson('/api/health').catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ kind: 'invalid_response' })
  })

  it('aborts and throws a timeout ApiError after 5 seconds', async () => {
    vi.useFakeTimers()
    fetchMock.mockImplementation(hangingFetch)

    const result = fetchJson('/api/health').catch((e: unknown) => e)
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - 1)
    const init = fetchMock.mock.calls[0]?.[1]
    expect(init?.signal?.aborted).toBe(false)

    await vi.advanceTimersByTimeAsync(1)

    expect(REQUEST_TIMEOUT_MS).toBe(5000)
    expect(init?.signal?.aborted).toBe(true)
    const error = await result
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ kind: 'timeout' })
  })

  it('clears the timeout once the request finishes', async () => {
    vi.useFakeTimers()
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok' }))

    await fetchJson('/api/health')

    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('typed endpoint helpers', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('getHealth calls /api/health and returns the D6 body', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok' }))

    await expect(getHealth()).resolves.toEqual({ status: 'ok' })
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/health')
  })

  it('getHealth rejects a 2xx body that does not match D6', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'fine' }))

    await expect(getHealth()).rejects.toMatchObject({
      kind: 'invalid_response',
    })
  })

  it('getReadiness calls /api/ready and returns the D6 body', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ready' }))

    await expect(getReadiness()).resolves.toEqual({ status: 'ready' })
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/ready')
  })

  it('getReadiness turns 503 not_ready into an http error', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'not_ready' }, 503))

    await expect(getReadiness()).rejects.toMatchObject({
      kind: 'http',
      status: 503,
    })
  })

  it('getReadiness rejects a body without a status field', async () => {
    fetchMock.mockResolvedValue(jsonResponse(['ready']))

    await expect(getReadiness()).rejects.toMatchObject({
      kind: 'invalid_response',
    })
  })
})

describe('sendJson', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('sends a JSON body with the CSRF header (M00 D7)', async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ id: 'x' }), { status: 201 }),
    )
    const body = await sendJson('POST', '/api/sessions', { a: 1 })
    expect(body).toEqual({ id: 'x' })
    const [path, init] = fetchMock.mock.calls[0]
    expect(path).toBe('/api/sessions')
    expect(init?.method).toBe('POST')
    expect(init?.body).toBe('{"a":1}')
    expect(init?.headers).toMatchObject({
      'X-App-Request': '1',
      'Content-Type': 'application/json',
    })
  })

  it('adds extra headers without dropping the CSRF header', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ version: 4 }))
    await sendJson('PUT', '/api/x', { a: 1 }, { 'If-Match': '"3"' })
    const [, init] = fetchMock.mock.calls[0] ?? []
    expect(init?.headers).toEqual({
      Accept: 'application/json',
      'Content-Type': 'application/json',
      'X-App-Request': '1',
      'If-Match': '"3"',
    })
  })

  it('returns null for 204 No Content', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    expect(await sendJson('DELETE', '/api/x')).toBeNull()
  })

  it('carries the code and safe message of a JSON error body', async () => {
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          error: { code: 'invalid_api_key_format', message: 'Bad format.' },
        }),
        { status: 422 },
      ),
    )
    const error = await sendJson('PUT', '/api/x', {}).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      kind: 'http',
      status: 422,
      code: 'invalid_api_key_format',
      message: 'Bad format.',
    })
  })

  it('keeps the ETag header and the error details of a refusal (M04 D8)', async () => {
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            code: 'invalid_canvas_graph',
            message: 'The canvas is not valid.',
            details: [
              { path: 'semantic_graph.nodes[0].label', code: 'too_long' },
              { path: 42, code: 'not a detail' },
            ],
          },
        }),
        { status: 422, headers: { ETag: '"7"' } },
      ),
    )
    const error = await sendJson('PUT', '/api/x', {}).catch((e: unknown) => e)
    expect(error).toMatchObject({
      status: 422,
      etag: '"7"',
      // Only well-formed `{path, code}` string pairs are kept.
      details: [{ path: 'semantic_graph.nodes[0].label', code: 'too_long' }],
    })
  })

  it('has no ETag or details when the refusal carries none', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ error: { code: 'not_found', message: 'Not Found' } }, 404),
    )
    const error = await sendJson('PUT', '/api/x', {}).catch((e: unknown) => e)
    expect(error).toMatchObject({ etag: undefined, details: [] })
  })

  it('aborts with an aborted ApiError when the caller signal fires', async () => {
    fetchMock.mockImplementation(hangingFetch)
    const caller = new AbortController()
    const pending = sendJson('PUT', '/api/x', {}, undefined, caller.signal)
    caller.abort()
    const error = await pending.catch((e: unknown) => e)
    expect(error).toMatchObject({ kind: 'aborted' })
  })

  it('keeps a generic message when the error body is not the D6 shape', async () => {
    fetchMock.mockResolvedValue(new Response('<html>', { status: 500 }))
    const error = await sendJson('POST', '/api/x').catch((e: unknown) => e)
    expect(error).toMatchObject({ kind: 'http', status: 500, code: undefined })
  })
})
