import { useEffect, useState } from 'react'
import { ApiError } from '../api/http'
import type { SessionStateView } from '../api/interview'
import { getSessionJob, requestReport } from '../reports/api'
import { EXIT_REASON_TEXT, PHASE_LABELS } from './phaseLabels'

interface Props {
  state: SessionStateView
  sessionId: string
  /** Shows the session's report view. */
  onOpenReport: () => void
}

// The session already has a job or a report: open it instead of requesting.
const ALREADY_REQUESTED = new Set(['report_job_exists', 'report_exists'])

/**
 * How a completed interview ended (D2): the completion kind and each phase's
 * exit reason. It is not a score, and it says so. Unmet checklist items are
 * not listed: `SessionStateView` does not carry them (out of scope, REA-38).
 *
 * The report is requested only by the button's click (M06 D2, D8): finishing
 * the interview never starts one, and opening this view never POSTs. If the
 * session already has a job, the button opens it instead.
 */
export default function CompletedSummary({
  state,
  sessionId,
  onOpenReport,
}: Props) {
  // `null` while unknown: the button waits, so one click never requests twice.
  const [hasJob, setHasJob] = useState<boolean | null>(null)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let ignore = false
    getSessionJob(sessionId).then(
      (job) => {
        if (!ignore) setHasJob(job !== null)
      },
      () => {
        // Unknown: offer the request; a 409 then opens the existing job.
        if (!ignore) setHasJob(false)
      },
    )
    return () => {
      ignore = true
    }
  }, [sessionId])

  const request = () => {
    setSending(true)
    setError(null)
    requestReport(sessionId).then(
      () => {
        onOpenReport()
      },
      (failure: unknown) => {
        setSending(false)
        if (
          failure instanceof ApiError &&
          failure.code !== undefined &&
          ALREADY_REQUESTED.has(failure.code)
        ) {
          onOpenReport()
          return
        }
        setError(
          failure instanceof ApiError && failure.kind === 'http'
            ? failure.message
            : 'The report could not be requested.',
        )
      },
    )
  }

  return (
    <section className="completed" aria-labelledby="completed-title">
      <h2 id="completed-title">Interview completed</h2>
      <p>
        {state.completion_kind === 'full'
          ? 'You reached the end of the interview.'
          : 'You finished the interview early.'}
      </p>
      <ul>
        {state.phases.map((phase) => (
          <li key={phase.id}>
            {PHASE_LABELS[phase.id]}:{' '}
            {phase.exit_reason === null
              ? 'not reached'
              : EXIT_REASON_TEXT[phase.exit_reason]}
          </li>
        ))}
      </ul>
      <p>
        Completing the interview, or any phase of it, is not a score. It only
        says how the interview ended.
      </p>
      {hasJob === true ? (
        <button type="button" onClick={onOpenReport}>
          Open report
        </button>
      ) : (
        <>
          <p>
            A report scores your interview against the scenario’s rubric. It
            uses this session’s provider and model, and its calls are billed.
          </p>
          <button
            type="button"
            onClick={request}
            disabled={hasJob === null || sending}
          >
            Request report
          </button>
        </>
      )}
      {error !== null && <p role="alert">{error}</p>}
    </section>
  )
}
