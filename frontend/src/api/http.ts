// Small HTTP helpers for the backend API.
//
// Always call them with a relative `/api/...` path. In development the Vite
// proxy forwards it to the backend; in production FastAPI serves the page and
// the API from the same origin. There is deliberately no base URL setting, so
// the browser never talks to any other host.

export const REQUEST_TIMEOUT_MS = 5000

/**
 * Sent on every state-changing request. The backend refuses a POST, PUT or
 * DELETE without it (M00 D7, CSRF protection): a plain cross-site form cannot
 * set custom headers.
 */
export const MUTATION_HEADERS = {
  Accept: 'application/json',
  'Content-Type': 'application/json',
  'X-App-Request': '1',
} as const

/** `GET /api/health` (M00 D6). Answers 200 without touching the database. */
export interface HealthResponse {
  status: 'ok'
}

/** `GET /api/ready` (M00 D6). 200 with `ready`, otherwise 503 with `not_ready`. */
export interface ReadinessResponse {
  status: 'ready' | 'not_ready'
}

export type ApiErrorKind =
  | 'http'
  | 'network'
  | 'timeout'
  | 'invalid_response'
  /** The caller's own `signal` cancelled the request (not the timeout). */
  | 'aborted'

/** One entry of `error.details` (M04 D8): a path and a code, never a value. */
export interface ErrorDetail {
  path: string
  code: string
}

/** Every failure of these helpers is an `ApiError`, so callers can check `kind`. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind
  /** The HTTP status, only for `kind === 'http'`. */
  readonly status: number | undefined
  /** The backend's error code (`{"error": {"code": ...}}`), when it sent one. */
  readonly code: string | undefined
  /**
   * The response's `ETag` header, when it sent one. A 412 `stale_canvas_write`
   * and a 409 `canvas_out_of_sync` carry the draft's current version there
   * (M04 D8, D10).
   */
  readonly etag: string | undefined
  /** `error.details` of a refusal (M04 D8); empty when it sent none. */
  readonly details: readonly ErrorDetail[]
  /**
   * The response's `X-Request-ID` header (M00), when it sent one. The generic
   * message of an unknown error code shows it, so a user can report it (REA-88).
   */
  readonly requestId: string | undefined

  constructor(
    kind: ApiErrorKind,
    message: string,
    status?: number,
    code?: string,
    extra: {
      etag?: string
      details?: readonly ErrorDetail[]
      requestId?: string
    } = {},
  ) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.status = status
    this.code = code
    this.etag = extra.etag
    this.details = extra.details ?? []
    this.requestId = extra.requestId
  }
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** The backend's `X-Request-ID` of a response (M00), if it sent one. */
export function requestIdOf(response: Response): string | undefined {
  return response.headers.get('X-Request-ID') ?? undefined
}

/** The well-formed `{path, code}` entries of `error.details`; others are dropped. */
function detailsOf(value: unknown): ErrorDetail[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((entry: unknown) =>
    isObject(entry) &&
    typeof entry.path === 'string' &&
    typeof entry.code === 'string'
      ? [{ path: entry.path, code: entry.code }]
      : [],
  )
}

/**
 * The `ApiError` for a non-2xx response. The backend's error body
 * (`{"error": {"code", "message"}}`, M00 D6) carries a message written for
 * users, so it is shown as is; anything else gets a generic message. The
 * `ETag` header and `error.details` are kept for the canvas (M04 D8).
 */
export async function errorFromResponse(
  path: string,
  response: Response,
): Promise<ApiError> {
  let body: unknown = null
  try {
    body = await response.json()
  } catch {
    // Not JSON (a proxy error page, for example): keep the generic message.
  }
  const error = isObject(body) ? body.error : undefined
  const etag = response.headers.get('ETag') ?? undefined
  const requestId = requestIdOf(response)
  if (
    isObject(error) &&
    typeof error.code === 'string' &&
    typeof error.message === 'string'
  ) {
    return new ApiError('http', error.message, response.status, error.code, {
      etag,
      details: detailsOf(error.details),
      requestId,
    })
  }
  return new ApiError(
    'http',
    `${path} answered ${String(response.status)}`,
    response.status,
    undefined,
    { etag, requestId },
  )
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  body?: unknown
  timeoutMs?: number
  /** Added to the default headers, for example `If-Match` (M04 D8). */
  headers?: Record<string, string>
  /** Lets the caller cancel the request, for example when a view goes away. */
  signal?: AbortSignal
}

/**
 * Send a request and return its parsed JSON body, or `null` for 204.
 *
 * Throws `ApiError` on a non-2xx status, a network failure, a body that is not
 * JSON, or no answer within the timeout. The body is `unknown`: the typed
 * functions check its shape before trusting it.
 */
async function request(
  path: string,
  options: RequestOptions,
): Promise<unknown> {
  const method = options.method ?? 'GET'
  // fetch has no timeout option. An AbortController lets us cancel the request
  // ourselves; fetch then rejects with an AbortError.
  const controller = new AbortController()
  const timer = setTimeout(() => {
    controller.abort()
  }, options.timeoutMs ?? REQUEST_TIMEOUT_MS)
  // The caller's signal aborts the same controller; `aborted()` tells the two
  // causes apart afterwards.
  const caller = options.signal
  const onCallerAbort = () => {
    controller.abort()
  }
  if (caller?.aborted === true) controller.abort()
  caller?.addEventListener('abort', onCallerAbort)
  const aborted = (): ApiError =>
    caller?.aborted === true
      ? new ApiError('aborted', `${path} was cancelled`)
      : new ApiError('timeout', `${path} timed out`)

  try {
    let response: Response
    try {
      response = await fetch(path, {
        method: method === 'GET' ? undefined : method,
        headers: {
          ...(method === 'GET'
            ? { Accept: 'application/json' }
            : MUTATION_HEADERS),
          ...options.headers,
        },
        body:
          options.body === undefined ? undefined : JSON.stringify(options.body),
        signal: controller.signal,
      })
    } catch {
      if (controller.signal.aborted) throw aborted()
      throw new ApiError('network', `${path} could not be reached`)
    }

    if (!response.ok) {
      throw await errorFromResponse(path, response)
    }
    if (response.status === 204) {
      return null
    }

    try {
      return (await response.json()) as unknown
    } catch {
      // The timeout also cancels a body that is still downloading.
      if (controller.signal.aborted) throw aborted()
      throw new ApiError('invalid_response', `${path} did not return JSON`)
    }
  } finally {
    clearTimeout(timer)
    caller?.removeEventListener('abort', onCallerAbort)
  }
}

/** GET a JSON resource. */
export function fetchJson(path: string, timeoutMs?: number): Promise<unknown> {
  return request(path, { timeoutMs })
}

/**
 * POST, PUT or DELETE with an optional JSON body. Resolves `null` for 204.
 * `headers` are added to the mutation headers, never instead of them.
 */
export function sendJson(
  method: 'POST' | 'PUT' | 'DELETE',
  path: string,
  body?: unknown,
  headers?: Record<string, string>,
  signal?: AbortSignal,
): Promise<unknown> {
  return request(path, { method, body, headers, signal })
}

function hasStatus(body: unknown): body is { status: unknown } {
  return typeof body === 'object' && body !== null && 'status' in body
}

/** Calls `/api/health`. Throws `ApiError` unless the answer matches D6. */
export async function getHealth(): Promise<HealthResponse> {
  const body = await fetchJson('/api/health')
  if (hasStatus(body) && body.status === 'ok') {
    return { status: body.status }
  }
  throw new ApiError(
    'invalid_response',
    '/api/health returned an unexpected body',
  )
}

/**
 * Calls `/api/ready`. Throws `ApiError` unless the answer matches D6.
 *
 * A 503 `not_ready` answer is not a 2xx response, so it throws an `http` error
 * with `status: 503`.
 */
export async function getReadiness(): Promise<ReadinessResponse> {
  const body = await fetchJson('/api/ready')
  if (
    hasStatus(body) &&
    (body.status === 'ready' || body.status === 'not_ready')
  ) {
    return { status: body.status }
  }
  throw new ApiError(
    'invalid_response',
    '/api/ready returned an unexpected body',
  )
}
