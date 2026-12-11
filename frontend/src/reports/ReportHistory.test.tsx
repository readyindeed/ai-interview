import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ReportHistory from './ReportHistory'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const ROWS = [
  {
    report_id: 'r2',
    session_id: 's2',
    scenario_id: 'url-shortener',
    created_at: '2026-12-11T10:00:00Z',
    overall_score: '70.05',
  },
  {
    report_id: 'r1',
    session_id: 's1',
    scenario_id: 'url-shortener',
    created_at: '2026-12-10T10:00:00Z',
    overall_score: null,
  },
]

describe('ReportHistory', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('loads nothing until a scenario is chosen', () => {
    render(<ReportHistory scenarioId={null} onOpen={vi.fn()} />)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('lists the scenario’s reports and opens one', async () => {
    fetchMock.mockResolvedValue(jsonResponse(ROWS))
    const onOpen = vi.fn()
    render(<ReportHistory scenarioId="url-shortener" onOpen={onOpen} />)
    const buttons = await screen.findAllByRole('button', { name: /Report of/ })
    expect(buttons.map((b) => b.textContent)).toEqual([
      expect.stringContaining('70.1') as unknown,
      expect.stringContaining('Not enough evidence') as unknown,
    ])
    fireEvent.click(buttons[1])
    expect(onOpen).toHaveBeenCalledWith('s1')
    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/reports?scenario_id=url-shortener',
    )
  })

  it('says when there is none', async () => {
    fetchMock.mockResolvedValue(jsonResponse([]))
    render(<ReportHistory scenarioId="url-shortener" onOpen={vi.fn()} />)
    expect(
      await screen.findByText('No reports for this scenario yet.'),
    ).toBeTruthy()
  })
})
