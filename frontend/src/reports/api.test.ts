import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import {
  type JobEvent,
  getReport,
  getSessionJob,
  listReports,
  requestReport,
  resumeJob,
  streamJobEvents,
} from './api'

const SESSION = '11111111-1111-4111-8111-111111111111'
const JOB = '22222222-2222-4222-8222-222222222222'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function refusal(status: number, code: string): Response {
  return jsonResponse({ error: { code, message: `${code} text` } }, status)
}

function sse(...events: { type: string; data: unknown }[]): Response {
  const body = events
    .map(
      (e, i) =>
        `event: ${e.type}\nid: ${String(i + 1)}\ndata: ${JSON.stringify({
          type: e.type,
          seq: i + 1,
          job_id: JOB,
          data: e.data,
        })}\n\n`,
    )
    .join(': ping\n\n')
  return new Response(body, {
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

const STATUS = {
  status: 'running',
  progress: { total: 6, done: 1, failed: 0 },
  attempt: 1,
  error: null,
  repeat_billing_possible: false,
}

function headersOf(init: RequestInit | undefined): Record<string, string> {
  return init?.headers as Record<string, string>
}

describe('report API client (M06 D8, D9)', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('requests a report with the CSRF header and an empty body', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ job: { id: JOB, status: 'pending' } }, 202),
    )
    const job = await requestReport(SESSION)
    expect(job.id).toBe(JOB)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`/api/sessions/${SESSION}/report-jobs`)
    expect(init?.method).toBe('POST')
    expect(headersOf(init)['X-App-Request']).toBe('1')
    expect(init?.body).toBe('{}')
  })

  it('resumes a job with the CSRF header and an empty body', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ job: { id: JOB, status: 'running' } }, 202),
    )
    await resumeJob(JOB)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`/api/report-jobs/${JOB}/resume`)
    expect(init?.method).toBe('POST')
    expect(headersOf(init)['X-App-Request']).toBe('1')
    expect(init?.body).toBe('{}')
  })

  it('passes a refusal on as an ApiError with its code', async () => {
    fetchMock.mockResolvedValue(refusal(422, 'provider_key_missing'))
    await expect(requestReport(SESSION)).rejects.toMatchObject({
      kind: 'http',
      status: 422,
      code: 'provider_key_missing',
    })
  })

  it('finds no job or report as null, without a POST', async () => {
    fetchMock.mockImplementation((input) =>
      Promise.resolve(
        (input as string).endsWith('/report-job')
          ? refusal(404, 'report_job_not_found')
          : refusal(404, 'report_not_found'),
      ),
    )
    expect(await getSessionJob(SESSION)).toBeNull()
    expect(await getReport(SESSION)).toBeNull()
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual([
      undefined,
      undefined,
    ])
  })

  it('still throws when the session itself is unknown', async () => {
    fetchMock.mockResolvedValue(refusal(404, 'session_not_found'))
    await expect(getReport(SESSION)).rejects.toBeInstanceOf(ApiError)
  })

  it('lists the reports of one scenario', async () => {
    fetchMock.mockResolvedValue(jsonResponse([]))
    expect(await listReports('url shortener&x')).toEqual([])
    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/reports?scenario_id=url%20shortener%26x',
    )
  })

  it('streams job events with GET and no CSRF header', async () => {
    fetchMock.mockResolvedValue(
      sse(
        { type: 'job.status', data: STATUS },
        {
          type: 'job.progress',
          data: { criterion_id: 'capacity', done: 2, failed: 0, total: 6 },
        },
        { type: 'job.completed', data: { report_id: 'r1' } },
      ),
    )
    const seen: JobEvent[] = []
    const outcome = await streamJobEvents(JOB, {
      signal: new AbortController().signal,
      onEvent: (event) => seen.push(event),
    })
    expect(outcome).toEqual({ kind: 'ended' })
    expect(seen.map((e) => e.type)).toEqual([
      'job.status',
      'job.progress',
      'job.completed',
    ])
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe(`/api/report-jobs/${JOB}/events`)
    expect(init?.method).toBe('GET')
    expect(headersOf(init)).toEqual({ Accept: 'text/event-stream' })
  })

  it('skips an unknown event type', async () => {
    fetchMock.mockResolvedValue(
      sse(
        { type: 'job.status', data: STATUS },
        { type: 'job.something_new', data: {} },
      ),
    )
    const seen: string[] = []
    await streamJobEvents(JOB, {
      signal: new AbortController().signal,
      onEvent: (event) => seen.push(event.type),
    })
    expect(seen).toEqual(['job.status'])
  })

  it('reports an aborted stream as aborted', async () => {
    const controller = new AbortController()
    fetchMock.mockImplementation(() => {
      controller.abort()
      return Promise.reject(new DOMException('aborted', 'AbortError'))
    })
    const outcome = await streamJobEvents(JOB, {
      signal: controller.signal,
      onEvent: () => undefined,
    })
    expect(outcome).toEqual({ kind: 'aborted' })
  })

  it('throws the JSON refusal of an unknown job', async () => {
    fetchMock.mockResolvedValue(refusal(404, 'report_job_not_found'))
    await expect(
      streamJobEvents(JOB, {
        signal: new AbortController().signal,
        onEvent: () => undefined,
      }),
    ).rejects.toMatchObject({ code: 'report_job_not_found' })
  })
})
