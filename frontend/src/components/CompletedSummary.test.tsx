import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SessionStateView } from '../api/interview'
import CompletedSummary from './CompletedSummary'

const SESSION = '11111111-1111-4111-8111-111111111111'

const STATE = {
  status: 'completed',
  completion_kind: 'early_finish',
  phases: [],
} as unknown as SessionStateView

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function refusal(
  status: number,
  code: string,
  message = `${code} text`,
): Response {
  return jsonResponse({ error: { code, message } }, status)
}

/** The button once it is enabled: it waits until the session's job is known. */
async function enabled(name: string): Promise<HTMLButtonElement> {
  const button = await screen.findByRole<HTMLButtonElement>('button', { name })
  await waitFor(() => {
    expect(button.disabled).toBe(false)
  })
  return button
}

describe('CompletedSummary report request (M06 D2, D8)', () => {
  const fetchMock = vi.fn<typeof fetch>()
  let posts: { url: string; headers: Record<string, string> }[]
  let onPost: () => Response

  beforeEach(() => {
    posts = []
    onPost = () => jsonResponse({ job: { id: 'j1', status: 'pending' } }, 202)
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  function withJob(job: Response) {
    fetchMock.mockImplementation((input, init) => {
      if (init?.method === 'POST') {
        posts.push({
          url: input as string,
          headers: init.headers as Record<string, string>,
        })
        return Promise.resolve(onPost())
      }
      return Promise.resolve(job.clone())
    })
  }

  it('requests a report only on a click, with the CSRF header, then opens it', async () => {
    withJob(refusal(404, 'report_job_not_found'))
    const onOpenReport = vi.fn()
    render(
      <CompletedSummary
        state={STATE}
        sessionId={SESSION}
        onOpenReport={onOpenReport}
      />,
    )
    const button = await enabled('Request report')
    expect(posts).toEqual([])
    fireEvent.click(button)
    await waitFor(() => {
      expect(onOpenReport).toHaveBeenCalledTimes(1)
    })
    expect(posts).toEqual([
      {
        url: `/api/sessions/${SESSION}/report-jobs`,
        headers: expect.objectContaining({ 'X-App-Request': '1' }) as unknown,
      },
    ])
  })

  it('opens an existing job without a request', async () => {
    withJob(jsonResponse({ job: { id: 'j1', status: 'running' } }))
    const onOpenReport = vi.fn()
    render(
      <CompletedSummary
        state={STATE}
        sessionId={SESSION}
        onOpenReport={onOpenReport}
      />,
    )
    fireEvent.click(await enabled('Open report'))
    expect(onOpenReport).toHaveBeenCalledTimes(1)
    expect(posts).toEqual([])
  })

  it('opens the report when another tab already requested it', async () => {
    withJob(refusal(404, 'report_job_not_found'))
    onPost = () => refusal(409, 'report_job_exists')
    const onOpenReport = vi.fn()
    render(
      <CompletedSummary
        state={STATE}
        sessionId={SESSION}
        onOpenReport={onOpenReport}
      />,
    )
    fireEvent.click(await enabled('Request report'))
    await waitFor(() => {
      expect(onOpenReport).toHaveBeenCalledTimes(1)
    })
  })

  it('shows a refusal, such as a missing key, and stays', async () => {
    withJob(refusal(404, 'report_job_not_found'))
    onPost = () =>
      refusal(
        422,
        'provider_key_missing',
        'No API key is configured for this provider.',
      )
    const onOpenReport = vi.fn()
    render(
      <CompletedSummary
        state={STATE}
        sessionId={SESSION}
        onOpenReport={onOpenReport}
      />,
    )
    fireEvent.click(await enabled('Request report'))
    expect((await screen.findByRole('alert')).textContent).toBe(
      'No API key is configured for this provider.',
    )
    expect(onOpenReport).not.toHaveBeenCalled()
  })

  it('still says that completing is not a score', async () => {
    withJob(refusal(404, 'report_job_not_found'))
    render(
      <CompletedSummary
        state={STATE}
        sessionId={SESSION}
        onOpenReport={vi.fn()}
      />,
    )
    await enabled('Request report')
    expect(screen.getByText(/is not a score/)).toBeTruthy()
  })
})
