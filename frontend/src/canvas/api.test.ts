import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import { getCanvas, putCanvas } from './api'
import type { CanvasDocument } from './model'

const SESSION = '11111111-1111-4111-8111-111111111111'

const DOCUMENT: CanvasDocument = {
  semantic_graph: {
    schema_version: 1,
    nodes: [{ id: 'n1', type: 'client', label: 'Browser' }],
    edges: [],
  },
  layout: { nodes: { n1: { x: 1, y: 2 } }, edges: {} },
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('canvas API client (M04 D8)', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('getCanvas returns the version and the document', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ version: 3, schema_version: 1, ...DOCUMENT }),
    )

    const draft = await getCanvas(SESSION)

    expect(draft).toEqual({ version: 3, document: DOCUMENT })
    const [path, init] = fetchMock.mock.calls[0] ?? []
    expect(path).toBe(`/api/sessions/${SESSION}/canvas`)
    expect(init?.method).toBeUndefined()
  })

  it('getCanvas refuses a body without a numeric version', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ ...DOCUMENT }))
    const error = await getCanvas(SESSION).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).kind).toBe('invalid_response')
  })

  it('getCanvas refuses a body without a graph and layout', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ version: 0 }))
    const error = await getCanvas(SESSION).catch((e: unknown) => e)
    expect((error as ApiError).kind).toBe('invalid_response')
  })

  it('putCanvas sends the whole document with If-Match and the CSRF header', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ version: 4 }))

    const version = await putCanvas(SESSION, 3, DOCUMENT)

    expect(version).toBe(4)
    const [path, init] = fetchMock.mock.calls[0] ?? []
    expect(path).toBe(`/api/sessions/${SESSION}/canvas`)
    expect(init?.method).toBe('PUT')
    expect(init?.headers).toMatchObject({
      'If-Match': '"3"',
      'X-App-Request': '1',
      'Content-Type': 'application/json',
    })
    expect(JSON.parse(init?.body as string)).toEqual({
      schema_version: 1,
      ...DOCUMENT,
    })
  })

  it('putCanvas surfaces a 412 as an ApiError with its code', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        { error: { code: 'stale_canvas_write', message: 'Changed.' } },
        412,
      ),
    )
    const error = await putCanvas(SESSION, 3, DOCUMENT).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(412)
    expect((error as ApiError).code).toBe('stale_canvas_write')
  })

  it('putCanvas refuses an answer without a numeric version', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ semantic_graph: {} }))
    const error = await putCanvas(SESSION, 3, DOCUMENT).catch((e: unknown) => e)
    expect((error as ApiError).kind).toBe('invalid_response')
  })
})
