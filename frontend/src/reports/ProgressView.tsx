import type { JobStatusData } from './api'

interface Props {
  job: JobStatusData
  /** Called only from the Resume button's click: never on load (D14). */
  onResume: () => void
  /** A resume request is on its way. */
  resuming: boolean
}

// D14: checkpoints do not give exactly-once billing, and the user must know
// before choosing to resume.
const COST_NOTICE =
  'Resuming can repeat provider calls and their cost: calls that were running ' +
  'when the job stopped run again.'

/**
 * A report job's state (M06 D9, A8). Resume is offered for an interrupted job
 * and for a failure the user can fix; a failure resuming cannot fix shows its
 * error only. All error text is the backend's fixed text.
 */
export default function ProgressView({ job, onResume, resuming }: Props) {
  const { done, total } = job.progress
  const canResume =
    job.status === 'interrupted' ||
    (job.status === 'failed' && job.error?.retryable === true)

  return (
    <section
      className="report-progress"
      aria-labelledby="report-progress-title"
    >
      <h2 id="report-progress-title">Report</h2>
      {(job.status === 'pending' || job.status === 'running') && (
        <p role="status">
          {job.status === 'pending'
            ? 'Waiting to start the evaluation…'
            : 'Evaluating your interview against the rubric…'}
        </p>
      )}
      {job.status === 'completed' && <p role="status">The report is ready.</p>}
      {job.status === 'failed' && job.error !== null && (
        <p role="alert">{job.error.message}</p>
      )}
      {job.status === 'interrupted' && (
        <p role="alert">
          The report was interrupted because the app stopped. Nothing resumes on
          its own.
        </p>
      )}

      <progress
        aria-label="Criteria evaluated"
        aria-valuenow={done}
        aria-valuemin={0}
        aria-valuemax={total}
        value={done}
        max={Math.max(total, 1)}
      />
      <p>{`${String(done)} of ${String(total)} criteria evaluated`}</p>
      {job.progress.failed > 0 && (
        <p>{`${String(job.progress.failed)} could not be evaluated.`}</p>
      )}

      {job.repeat_billing_possible && (
        <p className="notice">
          This report was resumed: a provider call made before it stopped may
          have been made, and billed, again.
        </p>
      )}

      {canResume && (
        <>
          <p className="notice">{COST_NOTICE}</p>
          <button type="button" onClick={onResume} disabled={resuming}>
            Resume report
          </button>
        </>
      )}
    </section>
  )
}
