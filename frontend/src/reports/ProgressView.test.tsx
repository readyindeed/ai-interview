import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { JobErrorData, JobStatus, JobStatusData } from './api'
import ProgressView from './ProgressView'

function status(
  state: JobStatus,
  error: JobErrorData | null = null,
  extra: Partial<JobStatusData> = {},
): JobStatusData {
  return {
    status: state,
    progress: { total: 6, done: 2, failed: 0 },
    attempt: 1,
    error,
    repeat_billing_possible: false,
    ...extra,
  }
}

const RETRYABLE: JobErrorData = {
  code: 'provider_timeout',
  message: 'The report could not finish. Resume it to try again.',
  retryable: true,
}
const FINAL: JobErrorData = {
  code: 'decision_refused',
  message: 'The session’s model could not evaluate this interview.',
  retryable: false,
}

function show(job: JobStatusData, onResume = vi.fn()) {
  render(<ProgressView job={job} onResume={onResume} resuming={false} />)
  return onResume
}

const resume = () => screen.queryByRole('button', { name: 'Resume report' })
const resumeButton = () => screen.getByRole('button', { name: 'Resume report' })
const COST_NOTICE = /can repeat provider calls and their cost/

describe('ProgressView (M06 D9, A8)', () => {
  it('pending: waiting, with the progress and no Resume', () => {
    show(status('pending'))
    expect(screen.getByRole('status').textContent).toContain('Waiting to start')
    expect(screen.getByText('2 of 6 criteria evaluated')).toBeTruthy()
    expect(resume()).toBeNull()
  })

  it('running: done/total and no Resume', () => {
    show(status('running'))
    expect(screen.getByRole('status').textContent).toContain('Evaluating')
    const bar = screen.getByRole('progressbar', { name: 'Criteria evaluated' })
    expect(bar.getAttribute('aria-valuenow')).toBe('2')
    expect(bar.getAttribute('aria-valuemax')).toBe('6')
    expect(resume()).toBeNull()
  })

  it('failed and retryable: the safe error, Resume and the cost notice', () => {
    const onResume = show(status('failed', RETRYABLE))
    expect(screen.getByRole('alert').textContent).toContain(RETRYABLE.message)
    expect(screen.getByText(COST_NOTICE)).toBeTruthy()
    expect(onResume).not.toHaveBeenCalled() // never on its own
    fireEvent.click(resumeButton())
    expect(onResume).toHaveBeenCalledTimes(1)
  })

  it('failed and not retryable: the error without Resume', () => {
    show(status('failed', FINAL))
    expect(screen.getByRole('alert').textContent).toContain(FINAL.message)
    expect(resume()).toBeNull()
    expect(screen.queryByText(COST_NOTICE)).toBeNull()
  })

  it('interrupted: Resume and the cost notice', () => {
    const onResume = show(status('interrupted'))
    expect(screen.getByRole('alert').textContent).toContain('interrupted')
    expect(screen.getByText(COST_NOTICE)).toBeTruthy()
    expect(onResume).not.toHaveBeenCalled()
    fireEvent.click(resumeButton())
    expect(onResume).toHaveBeenCalledTimes(1)
  })

  it('completed: ready, without Resume', () => {
    show(
      status('completed', null, { progress: { total: 6, done: 6, failed: 0 } }),
    )
    expect(screen.getByRole('status').textContent).toContain('ready')
    expect(resume()).toBeNull()
  })

  it('says a resumed job may have repeated calls', () => {
    show(status('running', null, { attempt: 2, repeat_billing_possible: true }))
    expect(
      screen.getByText(/may have been made, and billed, again/),
    ).toBeTruthy()
  })

  it('disables Resume while a resume is being sent', () => {
    render(
      <ProgressView job={status('interrupted')} onResume={vi.fn()} resuming />,
    )
    expect((resume() as HTMLButtonElement).disabled).toBe(true)
  })
})
