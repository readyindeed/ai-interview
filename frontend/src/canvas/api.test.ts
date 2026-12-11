import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import {
  getCanvas,
  getCanvasRevision,
  keepaliveBody,
  putCanvas,
  sendKeepalive,
  versionFromEtag,
} from './api'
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

  it('putCanvas is cancelled by the caller signal while it runs', async () => {
    fetchMock.mockImplementation(
      (_input, init) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new DOMException('aborted', 'AbortError'))
          })
        }),
    )
    const controller = new AbortController()
    const pending = putCanvas(SESSION, 3, DOCUMENT, controller.signal)
    controller.abort()
    const error = await pending.catch((e: unknown) => e)
    expect(error).toMatchObject({ kind: 'aborted' })
  })

  it('versionFromEtag reads a strong ETag only', () => {
    expect(versionFromEtag('"12"')).toBe(12)
    expect(versionFromEtag('"0"')).toBe(0)
    expect(versionFromEtag('W/"3"')).toBeNull()
    expect(versionFromEtag('"03"')).toBeNull()
    expect(versionFromEtag('*')).toBeNull()
    expect(versionFromEtag(undefined)).toBeNull()
  })

  it('keepaliveBody measures the encoded bytes, not the string length', () => {
    // 30 000 three-byte characters: 30 000 string units but 90 000 bytes.
    const big: CanvasDocument = {
      ...DOCUMENT,
      semantic_graph: {
        ...DOCUMENT.semantic_graph,
        nodes: [
          {
            id: 'n1',
            type: 'client',
            label: 'Browser',
            description: '\u20ac'.repeat(30_000),
          },
        ],
      },
    }
    expect(keepaliveBody(DOCUMENT)).not.toBeNull()
    expect(keepaliveBody(big)).toBeNull()
  })

  it('sendKeepalive sends one keepalive PUT with If-Match and the CSRF header', () => {
    fetchMock.mockResolvedValue(jsonResponse({ version: 4 }))
    const body = keepaliveBody(DOCUMENT)
    expect(body).not.toBeNull()
    sendKeepalive(SESSION, 3, body ?? '')
    const [path, init] = fetchMock.mock.calls[0] ?? []
    expect(path).toBe(`/api/sessions/${SESSION}/canvas`)
    expect(init).toMatchObject({ method: 'PUT', keepalive: true })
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

  it('sendKeepalive never throws, even when fetch rejects', () => {
    fetchMock.mockRejectedValue(new TypeError('offline'))
    expect(() => {
      sendKeepalive(SESSION, 3, '{}')
    }).not.toThrow()
  })

  it('putCanvas refuses an answer without a numeric version', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ semantic_graph: {} }))
    const error = await putCanvas(SESSION, 3, DOCUMENT).catch((e: unknown) => e)
    expect((error as ApiError).kind).toBe('invalid_response')
  })
})

describe('getCanvasRevision (M06 A12, REA-73)', () => {
  const fetchMock = vi.fn<typeof fetch>()
  const REVISION = '33333333-3333-4333-8333-333333333333'

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('GETs one frozen revision and returns its number and document', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        id: REVISION,
        revision_no: 3,
        reason: 'turn',
        created_at: '2026-12-11T10:00:00Z',
        ...DOCUMENT,
      }),
    )
    const revision = await getCanvasRevision(SESSION, REVISION)
    expect(revision).toEqual({ revisionNo: 3, document: DOCUMENT })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`/api/sessions/${SESSION}/canvas/revisions/${REVISION}`)
    expect(init?.method).toBeUndefined()
  })

  it('refuses an unexpected body', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ revision_no: 'x' }))
    await expect(getCanvasRevision(SESSION, REVISION)).rejects.toMatchObject({
      kind: 'invalid_response',
    })
  })
})
