import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from 'vitest'
import { installReactFlowJsdom } from '../canvas/testing/reactFlowJsdom'
import type { JobStatusData, Report } from './api'
import ReportPage from './ReportPage'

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

function events(...list: { type: string; data: unknown }[]): Response {
  const body = list
    .map(
      (e, i) =>
        `event: ${e.type}\ndata: ${JSON.stringify({ type: e.type, seq: i + 1, job_id: JOB, data: e.data })}\n\n`,
    )
    .join('')
  return new Response(body, {
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

function jobStatus(
  status: JobStatusData['status'],
  over: Partial<JobStatusData> = {},
): JobStatusData {
  return {
    status,
    progress: { total: 6, done: 2, failed: 0 },
    attempt: 1,
    error: null,
    repeat_billing_possible: false,
    ...over,
  }
}

function jobView(status: JobStatusData['status']) {
  return { job: { id: JOB, session_id: SESSION, ...jobStatus(status) } }
}

const SAID = 'Features first: shorten a link and redirect.'

const REPORT: Report = {
  id: 'r1',
  job_id: JOB,
  session_id: SESSION,
  overall_score: '55.56',
  overall_reason: null,
  evaluated_weight_ratio: '0.6429',
  phase_scores: {},
  criteria: [
    {
      criterion_id: 'requirements',
      title: 'Requirements and scope',
      phase: 'requirements_clarification',
      status: 'scored',
      score: 3,
      weight: 2,
      rationale: 'Good.',
      evidence: [
        {
          kind: 'message',
          alias: 'M1',
          message_id: 'm1',
          role: 'candidate',
          content: SAID,
        },
        {
          kind: 'canvas_revision',
          alias: 'R1',
          revision_id: 'rev1',
          revision_no: 1,
          node_ids: ['n1'],
          edge_ids: null,
        },
      ],
    },
  ],
  synthesis: { strengths: [], weaknesses: [], recommendations: [] },
  coverage: { coverage: {}, phase_transitions: [], checklist_labels: {} },
  versions: {
    rubric_version: 1,
    prompt_versions: {},
    workflow_version: 'report@1',
    provider: 'openai',
    quality_model: 'gpt',
    app_version: '0.1.0',
  },
  usage_totals: {
    input_tokens: 10,
    output_tokens: 5,
    cached_input_tokens: 0,
    estimated_cost_usd: 0.01,
    incomplete: false,
  },
  created_at: '2026-12-11T10:00:00Z',
}

const REVISION = {
  id: 'rev1',
  revision_no: 1,
  reason: 'report_request',
  created_at: '2026-12-11T10:00:00Z',
  semantic_graph: {
    schema_version: 1,
    nodes: [{ id: 'n1', type: 'service', label: 'API gateway' }],
    edges: [],
  },
  layout: { nodes: { n1: { x: 0, y: 0 } }, edges: {} },
}

type Handler = (
  url: string,
  init: RequestInit | undefined,
) => Response | undefined

describe('ReportPage (M06 D8, D9, D14)', () => {
  const fetchMock = vi.fn<typeof fetch>()
  let posts: string[]

  beforeAll(() => {
    installReactFlowJsdom()
  })

  function serve(handler: Handler) {
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      if (init?.method === 'POST') posts.push(url)
      const answer = handler(url, init)
      return answer === undefined
        ? Promise.reject(new Error(`unexpected request: ${url}`))
        : Promise.resolve(answer)
    })
  }

  beforeEach(() => {
    posts = []
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('shows a stored report without asking for anything', async () => {
    serve((url) =>
      url === `/api/sessions/${SESSION}/report`
        ? jsonResponse({ report: REPORT })
        : undefined,
    )
    render(<ReportPage sessionId={SESSION} />)
    expect(await screen.findByText('55.6')).toBeTruthy()
    expect(posts).toEqual([])
  })

  it('after a reload, follows the existing job and makes no POST', async () => {
    let reportReady = false
    serve((url) => {
      if (url === `/api/sessions/${SESSION}/report`)
        return reportReady
          ? jsonResponse({ report: REPORT })
          : refusal(404, 'report_not_found')
      if (url === `/api/sessions/${SESSION}/report-job`)
        return jsonResponse(jobView('running'))
      if (url === `/api/report-jobs/${JOB}/events`) {
        reportReady = true
        return events(
          { type: 'job.status', data: jobStatus('running') },
          {
            type: 'job.progress',
            data: { criterion_id: 'scaling', done: 6, failed: 0, total: 6 },
          },
          { type: 'job.completed', data: { report_id: 'r1' } },
        )
      }
      return undefined
    })
    render(<ReportPage sessionId={SESSION} />)
    expect(await screen.findByText('55.6')).toBeTruthy()
    expect(posts).toEqual([])
  })

  it('never resumes on its own; Resume is a click, then a new stream', async () => {
    let resumed = false
    serve((url, init) => {
      if (url === `/api/sessions/${SESSION}/report`)
        return refusal(404, 'report_not_found')
      if (url === `/api/sessions/${SESSION}/report-job`)
        return jsonResponse(jobView('interrupted'))
      if (url === `/api/report-jobs/${JOB}/resume`) {
        expect((init?.headers as Record<string, string>)['X-App-Request']).toBe(
          '1',
        )
        resumed = true
        return jsonResponse(jobView('running'), 202)
      }
      if (url === `/api/report-jobs/${JOB}/events`)
        return resumed
          ? events(
              {
                type: 'job.status',
                data: jobStatus('running', {
                  attempt: 2,
                  repeat_billing_possible: true,
                }),
              },
              {
                type: 'job.failed',
                data: {
                  code: 'decision_refused',
                  message: 'Cannot evaluate.',
                  retryable: false,
                },
              },
            )
          : events({ type: 'job.status', data: jobStatus('interrupted') })
      return undefined
    })
    render(<ReportPage sessionId={SESSION} />)
    const resume = await screen.findByRole('button', { name: 'Resume report' })
    // Give an automatic resume, which must not exist, the time to happen.
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(posts).toEqual([])
    fireEvent.click(resume)
    expect(await screen.findByText('Cannot evaluate.')).toBeTruthy()
    expect(posts).toEqual([`/api/report-jobs/${JOB}/resume`])
    expect(screen.queryByRole('button', { name: 'Resume report' })).toBeNull()
  })

  it('says so when no report was requested', async () => {
    serve((url) => {
      if (url === `/api/sessions/${SESSION}/report`)
        return refusal(404, 'report_not_found')
      if (url === `/api/sessions/${SESSION}/report-job`)
        return refusal(404, 'report_job_not_found')
      return undefined
    })
    render(<ReportPage sessionId={SESSION} />)
    expect(await screen.findByText(/No report was requested/)).toBeTruthy()
    expect(posts).toEqual([])
  })

  it('opens canvas evidence as the frozen revision, read-only', async () => {
    serve((url) => {
      if (url === `/api/sessions/${SESSION}/report`)
        return jsonResponse({ report: REPORT })
      if (url === `/api/sessions/${SESSION}/canvas/revisions/rev1`)
        return jsonResponse(REVISION)
      return undefined
    })
    render(<ReportPage sessionId={SESSION} />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Open canvas revision 1' }),
    )
    const viewer = await screen.findByRole('region', {
      name: 'Canvas revision 1',
    })
    await waitFor(() => {
      expect(viewer.textContent).toContain('API gateway')
    })
    expect(viewer.textContent).toContain('Cited: API gateway')
    // Read-only: no palette to add components, nothing saved.
    expect(viewer.querySelector('[aria-label="Add component"]')).toBeNull()
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT'),
    ).toBe(false)
  })

  it('opens the stream again after it could not connect', async () => {
    let attempts = 0
    let reportReady = false
    fetchMock.mockImplementation((input) => {
      const url = input as string
      if (url === `/api/sessions/${SESSION}/report`)
        return Promise.resolve(
          reportReady
            ? jsonResponse({ report: REPORT })
            : refusal(404, 'report_not_found'),
        )
      if (url === `/api/sessions/${SESSION}/report-job`)
        return Promise.resolve(jsonResponse(jobView('running')))
      if (url === `/api/report-jobs/${JOB}/events`) {
        attempts += 1
        if (attempts === 1)
          return Promise.reject(new TypeError('Failed to fetch'))
        reportReady = true
        return Promise.resolve(
          events(
            { type: 'job.status', data: jobStatus('running') },
            { type: 'job.completed', data: { report_id: 'r1' } },
          ),
        )
      }
      return Promise.reject(new Error(`unexpected request: ${url}`))
    })
    render(<ReportPage sessionId={SESSION} reconnectDelayMs={5} />)
    expect(await screen.findByText('55.6')).toBeTruthy()
    expect(attempts).toBe(2)
  })

  it('says so when a completed job has no readable report', async () => {
    serve((url) => {
      if (url === `/api/sessions/${SESSION}/report`)
        return refusal(404, 'report_not_found')
      if (url === `/api/sessions/${SESSION}/report-job`)
        return jsonResponse(jobView('running'))
      if (url === `/api/report-jobs/${JOB}/events`)
        return events(
          { type: 'job.status', data: jobStatus('running') },
          { type: 'job.completed', data: { report_id: 'r1' } },
        )
      return undefined
    })
    render(<ReportPage sessionId={SESSION} />)
    expect((await screen.findByRole('alert')).textContent).toContain(
      'could not be loaded',
    )
  })

  it('opens no stream when Resume answers after the page is gone', async () => {
    let answer: (response: Response) => void = () => undefined
    let streams = 0
    fetchMock.mockImplementation((input) => {
      const url = input as string
      if (url === `/api/sessions/${SESSION}/report`)
        return Promise.resolve(refusal(404, 'report_not_found'))
      if (url === `/api/sessions/${SESSION}/report-job`)
        return Promise.resolve(jsonResponse(jobView('interrupted')))
      if (url === `/api/report-jobs/${JOB}/events`) {
        streams += 1
        return Promise.resolve(
          events({ type: 'job.status', data: jobStatus('interrupted') }),
        )
      }
      if (url === `/api/report-jobs/${JOB}/resume`)
        return new Promise<Response>((resolve) => {
          answer = resolve
        })
      return Promise.reject(new Error(`unexpected request: ${url}`))
    })
    const { unmount } = render(<ReportPage sessionId={SESSION} />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Resume report' }),
    )
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        `/api/report-jobs/${JOB}/resume`,
        expect.anything(),
      )
    })
    const before = streams
    unmount()
    answer(jsonResponse(jobView('pending'), 202))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(streams).toBe(before)
  })
})
