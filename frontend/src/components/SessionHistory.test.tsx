import { fireEvent, render, screen, within } from '@testing-library/react'
import { StrictMode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SessionListItem, SessionListPage } from '../api/interview'
import SessionHistory from './SessionHistory'

const A = '11111111-1111-4111-8111-111111111111'
const B = '22222222-2222-4222-8222-222222222222'
const C = '33333333-3333-4333-8333-333333333333'

function item(over: Partial<SessionListItem> = {}): SessionListItem {
  return {
    id: A,
    scenario_id: 'url-shortener',
    scenario_title: 'Design a URL Shortener',
    provider: 'openai',
    status: 'completed',
    current_phase: 'completed',
    completion_kind: 'early_finish',
    created_at: '2026-12-11T10:00:00Z',
    updated_at: '2026-12-11T10:30:00Z',
    report_status: 'completed',
    usage_totals: {
      input_tokens: 1200,
      output_tokens: 300,
      cached_input_tokens: 0,
      estimated_cost_usd: 0.00225,
      incomplete: false,
    },
    ...over,
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('SessionHistory', () => {
  const fetchMock = vi.fn<typeof fetch>()
  let pages: (SessionListPage | Response)[]

  beforeEach(() => {
    pages = []
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockImplementation(() => {
      const next = pages.shift()
      if (next === undefined) return Promise.reject(new Error('no page'))
      return Promise.resolve(
        next instanceof Response ? next : jsonResponse(next),
      )
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  function renderHistory() {
    const onOpenSession = vi.fn()
    const onOpenReport = vi.fn()
    render(
      <SessionHistory
        onOpenSession={onOpenSession}
        onOpenReport={onOpenReport}
      />,
    )
    return { onOpenSession, onOpenReport }
  }

  it('lists sessions newest first and opens a session or its report', async () => {
    pages = [
      {
        items: [
          item({
            id: B,
            status: 'active',
            current_phase: 'capacity_estimation',
            completion_kind: null,
            report_status: null,
          }),
          item(),
        ],
        next_cursor: null,
      },
    ]
    const { onOpenSession, onOpenReport } = renderHistory()

    const rows = await screen.findAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/sessions?limit=20')

    const [active, done] = rows
    // Every call known: no "Some usage unknown." note.
    expect(done.textContent).not.toContain('Some usage unknown')
    expect(active.textContent).toContain('Design a URL Shortener')
    expect(active.textContent).toContain('In progress: Capacity estimation')
    expect(active.textContent).toContain('No report')
    // No report requested: only the interview can be opened.
    expect(
      within(active).queryByRole('button', { name: 'Open report' }),
    ).toBeNull()
    fireEvent.click(
      within(active).getByRole('button', { name: 'Open interview' }),
    )
    expect(onOpenSession).toHaveBeenCalledWith(B)

    expect(done.textContent).toContain('Finished early')
    expect(done.textContent).toContain('Report ready')
    expect(done.textContent).toContain('$0.002250')
    fireEvent.click(within(done).getByRole('button', { name: 'Open report' }))
    expect(onOpenReport).toHaveBeenCalledWith(A)
  })

  it('loads the next page with the cursor and appends it', async () => {
    pages = [
      { items: [item({ id: A })], next_cursor: 'abc_-1' },
      {
        items: [item({ id: C, scenario_title: 'Second page' })],
        next_cursor: null,
      },
    ]
    renderHistory()
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }))
    expect(await screen.findByText(/Second page/)).toBeDefined()
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      '/api/sessions?limit=20&cursor=abc_-1',
    )
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull()
  })

  it('shows "unknown" for unknown usage, never $0', async () => {
    pages = [
      {
        items: [
          item({
            usage_totals: {
              input_tokens: 0,
              output_tokens: 0,
              cached_input_tokens: 0,
              estimated_cost_usd: 0,
              incomplete: true,
            },
          }),
        ],
        next_cursor: null,
      },
    ]
    renderHistory()
    const row = await screen.findByRole('listitem')
    expect(row.textContent).toContain('Cost unknown')
    expect(row.textContent).toContain('tokens unknown')
    expect(row.textContent).not.toContain('$0')
    expect(row.textContent).toContain('Some usage unknown.')
  })

  it('marks a partial sum and falls back to the scenario id without a title', async () => {
    pages = [
      {
        items: [
          item({
            scenario_title: null,
            usage_totals: {
              input_tokens: 100,
              output_tokens: 20,
              cached_input_tokens: 0,
              estimated_cost_usd: 0.001,
              incomplete: true,
            },
          }),
        ],
        next_cursor: null,
      },
    ]
    renderHistory()
    const row = await screen.findByRole('listitem')
    expect(row.textContent).toContain('url-shortener')
    expect(row.textContent).toContain('$0.001000 (partial)')
    expect(row.textContent).toContain('Some usage unknown.')
  })

  it('says when there is none', async () => {
    pages = [{ items: [], next_cursor: null }]
    renderHistory()
    expect(await screen.findByText('No interviews yet.')).toBeDefined()
  })

  it('shows an error when the list cannot be loaded', async () => {
    pages = [jsonResponse({ error: { code: 'x', message: 'x' } }, 500)]
    renderHistory()
    expect((await screen.findByRole('alert')).textContent).toBe(
      'The past interviews could not be loaded.',
    )
  })

  it('keeps the newer answer under StrictMode, which runs the effect twice', async () => {
    // StrictMode mounts, cleans up and mounts again. The first run's request is
    // answered last here: its late answer must not replace the second's.
    let answerFirst!: (r: Response) => void
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          answerFirst = resolve
        }),
    )
    pages = [
      { items: [item({ id: B, scenario_title: 'Fresh' })], next_cursor: null },
    ]
    render(
      <StrictMode>
        <SessionHistory
          onOpenSession={() => undefined}
          onOpenReport={() => undefined}
        />
      </StrictMode>,
    )
    expect(await screen.findByText(/Fresh/)).toBeDefined()
    answerFirst(
      jsonResponse({
        items: [item({ scenario_title: 'Stale' })],
        next_cursor: null,
      }),
    )
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.queryByText(/Stale/)).toBeNull()
    expect(screen.getByText(/Fresh/)).toBeDefined()
  })

  it('ignores the answer of an unmounted request', async () => {
    let answer!: (r: Response) => void
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          answer = resolve
        }),
    )
    pages = [
      {
        items: [item({ id: B, scenario_title: 'Remount' })],
        next_cursor: null,
      },
    ]
    const view = render(
      <SessionHistory
        onOpenSession={() => undefined}
        onOpenReport={() => undefined}
      />,
    )
    view.unmount()
    // A new section mounts before the old request answers.
    render(
      <SessionHistory
        onOpenSession={() => undefined}
        onOpenReport={() => undefined}
      />,
    )
    expect(await screen.findByText(/Remount/)).toBeDefined()
    answer(
      jsonResponse({
        items: [item({ scenario_title: 'Stale' })],
        next_cursor: null,
      }),
    )
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.queryByText(/Stale/)).toBeNull()
    expect(screen.getAllByRole('listitem')).toHaveLength(1)
  })
})
