import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { CallNode, ExecutionDetail, SessionTree } from './api'
import ExecutionInspector from './ExecutionInspector'

const S = '11111111-1111-4111-8111-111111111111'
const DECISION = '22222222-2222-4222-8222-222222222222'
const REPORT_CALL = '33333333-3333-4333-8333-333333333333'
const JOB = '44444444-4444-4444-8444-444444444444'

function call(over: Partial<CallNode> = {}): CallNode {
  return {
    id: DECISION,
    session_id: S,
    turn_id: 'turn-1',
    report_job_id: null,
    parent_execution_id: null,
    task: 'decision',
    profile: 'fast',
    provider: 'openai',
    adapter: 'fake',
    model_requested: 'gpt-test',
    model_reported: null,
    prompt_id: 'decision',
    prompt_version: 'decision@6',
    prompt_sha256: null,
    attempt: 1,
    status: 'succeeded',
    error_code: null,
    input_tokens: null,
    output_tokens: 40,
    cached_input_tokens: null,
    reasoning_tokens: null,
    total_tokens: null,
    estimated_cost_usd: null,
    pricing_source: null,
    ttft_ms: null,
    latency_ms: null,
    started_at: '2026-12-13T10:00:00Z',
    finished_at: '2026-12-13T10:00:01Z',
    tool_executions: [
      {
        id: 'tool-1',
        llm_call_id: DECISION,
        turn_attempt: 1,
        iteration: 1,
        sequence: 1,
        tool_name: 'estimate_capacity',
        phase: 'capacity_estimation',
        status: 'succeeded',
        duration_ms: null,
        result_meta: { ok: true },
        created_at: '2026-12-13T10:00:01Z',
      },
    ],
    ...over,
  }
}

const TREE: SessionTree = {
  session: {
    id: S,
    scenario_id: 'url-shortener',
    provider: 'openai',
    status: 'completed',
    current_phase: 'completed',
    created_at: '2026-12-13T10:00:00Z',
  },
  call_count: 2,
  usage_totals: {
    input_tokens: 0,
    output_tokens: 40,
    cached_input_tokens: 0,
    estimated_cost_usd: 0,
    incomplete: true,
  },
  turns: [
    {
      id: 'turn-1',
      seq: 1,
      status: 'completed',
      attempt_count: 1,
      phase_at_start: 'capacity_estimation',
      error_code: null,
      workflow_version: '1',
      created_at: '2026-12-13T10:00:00Z',
      finished_at: '2026-12-13T10:00:02Z',
      committed_decision: { proposed_action: 'ask_question' },
      calls: [call()],
    },
  ],
  phase_summaries: [],
  report_jobs: [
    {
      id: JOB,
      status: 'completed',
      strategy: 'parallel',
      attempt: 1,
      provider: 'openai',
      quality_model: 'gpt-test',
      workflow_version: '1',
      error_code: null,
      created_at: '2026-12-13T10:01:00Z',
      started_at: '2026-12-13T10:01:00Z',
      finished_at: '2026-12-13T10:02:00Z',
      interrupted_at: null,
      call_count: 1,
      attempts: [
        {
          parent_execution_id: 'p-1',
          calls: [
            call({
              id: REPORT_CALL,
              turn_id: null,
              report_job_id: JOB,
              task: 'report_synthesis',
              profile: 'quality',
              tool_executions: [],
            }),
          ],
        },
      ],
    },
  ],
  other_calls: [],
}

const DETAIL: ExecutionDetail = {
  call: call(),
  context_meta: {
    items: [
      { item_id: 'a', action: 'kept' },
      { item_id: 'b', action: 'condensed' },
    ],
    events: [],
  },
  committed_turn_decision: { proposed_action: 'ask_question' },
  traces: [
    {
      id: 'trace-1',
      created_at: '2026-12-13T10:00:01Z',
      kind: 'llm_response',
      execution_id: 'e-1',
      payload: { text: '<img src=x onerror=alert(1)>' },
      payload_bytes: 2048,
      truncated: false,
      redaction_version: '1',
    },
  ],
  traces_note: null,
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('ExecutionInspector', () => {
  const fetchMock = vi.fn<typeof fetch>()
  const requests: { method: string; url: string }[] = []

  beforeEach(() => {
    requests.length = 0
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      const method = init?.method ?? 'GET'
      requests.push({ method, url })
      if (url.endsWith(`/api/inspector/sessions/${S}/executions`))
        return Promise.resolve(json(TREE))
      if (url.endsWith(`/api/inspector/executions/${DECISION}`))
        return Promise.resolve(json(DETAIL))
      if (url.endsWith(`/api/inspector/executions/${REPORT_CALL}`))
        return Promise.resolve(
          json({
            ...DETAIL,
            call: TREE.report_jobs[0].attempts[0].calls[0],
            committed_turn_decision: null,
            context_meta: null,
            traces: [],
            traces_note: 'Report calls write no debug traces (M06 A24).',
          }),
        )
      if (url.endsWith(`/api/inspector/report-jobs/${JOB}`))
        return Promise.resolve(
          json({ job: TREE.report_jobs[0], usage_totals: TREE.usage_totals }),
        )
      if (url.startsWith('/api/debug-traces') && method === 'DELETE')
        return Promise.resolve(new Response(null, { status: 204 }))
      if (url.startsWith('/api/sessions'))
        return Promise.resolve(json({ items: [], next_cursor: null }))
      if (url === '/api/settings/debug-tracing')
        return Promise.resolve(json({ enabled: false }))
      return Promise.reject(new Error(`unexpected ${url}`))
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('shows the session tree with exact call count and unknown, never 0', async () => {
    render(
      <ExecutionInspector
        initial={{ kind: 'session', sessionId: S }}
        onClose={() => undefined}
      />,
    )
    expect((await screen.findByTestId('call-count')).textContent).toContain('2')
    const turn = screen.getByText(/Turn 1/).closest('details')
    if (turn === null) throw new Error('no turn node')
    const row = within(turn).getByRole('row', { name: /decision/ })
    expect(row.textContent).toContain('unknown / 40')
    expect(row.textContent).toContain('estimate_capacity (succeeded)')
    expect(row.textContent).not.toContain('$0.000000')
    // Totals with unknown usage read "unknown", not 0.
    const totals = screen.getByTestId('call-count').closest('p')
    expect(totals?.textContent).toContain('Cost unknown, input tokens unknown')
    expect(await screen.findByText(/Job usage:/)).toBeTruthy()
  })

  it('opens an execution: fields, tools, committed decision, compression and traces as text', async () => {
    render(
      <ExecutionInspector
        initial={{ kind: 'session', sessionId: S }}
        onClose={() => undefined}
      />,
    )
    fireEvent.click(
      await screen.findByRole('button', { name: 'Open decision call' }),
    )
    const detail = await screen.findByLabelText('Execution detail')
    expect(
      within(detail).getByRole('row', { name: /Model reported/ }).textContent,
    ).toContain('unknown')
    expect(
      within(detail).getByRole('row', { name: /Estimated cost/ }).textContent,
    ).toContain('unknown')
    expect(within(detail).getByText('Committed turn decision')).toBeTruthy()
    expect(within(detail).getByText(/condensed/)).toBeTruthy()
    // The trace is shown as text: no element is created from it.
    expect(within(detail).getByText(/onerror=alert/)).toBeTruthy()
    expect(detail.querySelector('img')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Back to session' }))
    expect(await screen.findByTestId('call-count')).toBeTruthy()
  })

  it('says why a report call has no traces', async () => {
    render(
      <ExecutionInspector
        initial={{ kind: 'session', sessionId: S }}
        onClose={() => undefined}
      />,
    )
    fireEvent.click(
      await screen.findByRole('button', { name: 'Open report_synthesis call' }),
    )
    expect(
      await screen.findByText('Report calls write no debug traces (M06 A24).'),
    ).toBeTruthy()
    expect(screen.queryByText('Committed turn decision')).toBeNull()
  })

  it('deletes only this session traces after a confirmation', async () => {
    render(
      <ExecutionInspector
        initial={{ kind: 'session', sessionId: S }}
        onClose={() => undefined}
      />,
    )
    fireEvent.click(
      await screen.findByRole('button', {
        name: 'Delete traces for this session',
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(requests.some((r) => r.method === 'DELETE')).toBe(false)

    fireEvent.click(
      screen.getByRole('button', { name: 'Delete traces for this session' }),
    )
    fireEvent.click(
      screen.getByRole('button', { name: 'Delete session traces' }),
    )
    expect((await screen.findByRole('status')).textContent).toContain(
      "This session's debug traces were deleted.",
    )
    expect(requests.filter((r) => r.method === 'DELETE')).toEqual([
      { method: 'DELETE', url: `/api/debug-traces?session_id=${S}` },
    ])
  })

  it('lists sessions with the trace notice and the tracing toggle', async () => {
    render(
      <ExecutionInspector
        initial={{ kind: 'list' }}
        onClose={() => undefined}
      />,
    )
    expect(
      screen.getByText('Full traces store your interview text locally.'),
    ).toBeTruthy()
    expect(await screen.findByText('No interviews yet.')).toBeTruthy()
    expect(screen.getByRole('checkbox', { name: 'Debug tracing' })).toBeTruthy()
  })

  it('shows the server message for an unknown session', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve(
        json(
          { error: { code: 'not_found', message: 'Session not found.' } },
          404,
        ),
      ),
    )
    render(
      <ExecutionInspector
        initial={{ kind: 'session', sessionId: S }}
        onClose={() => undefined}
      />,
    )
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Session not found.',
    )
  })
})
