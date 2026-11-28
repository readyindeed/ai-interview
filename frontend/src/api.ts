// Small HTTP helper for the backend API.
//
// Always call it with a relative `/api/...` path. In development the Vite
// proxy forwards it to the backend; in production FastAPI serves the page and
// the API from the same origin. There is deliberately no base URL setting.

export const REQUEST_TIMEOUT_MS = 5000

/** `GET /api/health` (M00 D6). Answers 200 without touching the database. */
export interface HealthResponse {
  status: 'ok'
}

/** `GET /api/ready` (M00 D6). 200 with `ready`, otherwise 503 with `not_ready`. */
export interface ReadinessResponse {
  status: 'ready' | 'not_ready'
}

export type ApiErrorKind = 'http' | 'network' | 'timeout' | 'invalid_response'

/** Every failure of `fetchJson` is an `ApiError`, so callers can check `kind`. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind
  /** The HTTP status, only for `kind === 'http'`. */
  readonly status: number | undefined

  constructor(kind: ApiErrorKind, message: string, status?: number) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.status = status
  }
}

/**
 * GET a JSON resource and return its parsed body.
 *
 * Throws `ApiError` on a non-2xx status, a network failure, a body that is not
 * JSON, or no answer within `REQUEST_TIMEOUT_MS`. The body is `unknown`:
 * the typed functions below check its shape before trusting it.
 */
export async function fetchJson(path: string): Promise<unknown> {
  // fetch has no timeout option. An AbortController lets us cancel the request
  // ourselves; fetch then rejects with an AbortError.
  const controller = new AbortController()
  const timer = setTimeout(() => {
    controller.abort()
  }, REQUEST_TIMEOUT_MS)

  try {
    let response: Response
    try {
      response = await fetch(path, {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      })
    } catch {
      if (controller.signal.aborted) {
        throw new ApiError('timeout', `${path} timed out`)
      }
      throw new ApiError('network', `${path} could not be reached`)
    }

    if (!response.ok) {
      throw new ApiError(
        'http',
        `${path} answered ${String(response.status)}`,
        response.status,
      )
    }

    try {
      return (await response.json()) as unknown
    } catch {
      // The timeout also cancels a body that is still downloading.
      if (controller.signal.aborted) {
        throw new ApiError('timeout', `${path} timed out`)
      }
      throw new ApiError('invalid_response', `${path} did not return JSON`)
    }
  } finally {
    clearTimeout(timer)
  }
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
