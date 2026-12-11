import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../api/http'
import {
  type CanvasEvidence,
  type JobStatusData,
  type Report,
  type ReportJob,
  getReport,
  getSessionJob,
  resumeJob,
  streamJobEvents,
} from './api'
import CanvasRevisionViewer from './CanvasRevisionViewer'
import ProgressView from './ProgressView'
import ReportView from './ReportView'

interface Props {
  sessionId: string
  /** Tests shorten the wait before a broken stream is opened again. */
  reconnectDelayMs?: number
}

type State =
  | { kind: 'loading' }
  | { kind: 'none' }
  | { kind: 'progress'; jobId: string; job: JobStatusData }
  | { kind: 'report'; report: Report }
  | { kind: 'error'; message: string }

function statusOf(job: ReportJob): JobStatusData {
  return {
    status: job.status,
    progress: job.progress,
    attempt: job.attempt,
    error: job.error,
    repeat_billing_possible: job.repeat_billing_possible,
  }
}

function messageOf(error: unknown, fallback: string): string {
  return error instanceof ApiError && error.kind === 'http'
    ? error.message
    : fallback
}

const LIVE = new Set(['pending', 'running'])

/**
 * The report of one session (M06 D8, D9): the report if it exists, else its job's
 * progress. It only reads: a reload never requests a report (A22) and never
 * resumes one (D14). Resume is the button's click only.
 *
 * Progress comes from the job's SSE stream: a snapshot first, then live events.
 * A broken stream is opened again after a short wait, for a fresh snapshot; the
 * job itself is never affected by the stream.
 */
export default function ReportPage({
  sessionId,
  reconnectDelayMs = 2000,
}: Props) {
  const [state, setState] = useState<State>({ kind: 'loading' })
  const [resuming, setResuming] = useState(false)
  const [resumeError, setResumeError] = useState<string | null>(null)
  const [canvas, setCanvas] = useState<CanvasEvidence | null>(null)
  // Aborts the current stream when the page goes away or a new one starts.
  const stream = useRef<AbortController | null>(null)
  // False once the page is gone: a late answer then starts nothing.
  const mounted = useRef(true)

  const showReport = useCallback(async () => {
    const report = await getReport(sessionId)
    if (report !== null) setState({ kind: 'report', report })
    return report !== null
  }, [sessionId])

  const follow = useCallback(
    async (jobId: string) => {
      stream.current?.abort()
      const controller = new AbortController()
      stream.current = controller
      for (;;) {
        // Set by the callback below; an object, so the reads after it are not
        // narrowed away.
        const seen = { live: false, completed: false }
        let outcome: Awaited<ReturnType<typeof streamJobEvents>>
        try {
          outcome = await streamJobEvents(jobId, {
            signal: controller.signal,
            onEvent: (event) => {
              if (event.type === 'job.status') {
                seen.live = LIVE.has(event.data.status)
                seen.completed = event.data.status === 'completed'
                setState({ kind: 'progress', jobId, job: event.data })
              } else if (event.type === 'job.progress') {
                const { done, failed, total } = event.data
                setState((current) =>
                  current.kind === 'progress'
                    ? {
                        ...current,
                        job: {
                          ...current.job,
                          progress: { done, failed, total },
                        },
                      }
                    : current,
                )
              } else if (event.type === 'job.completed') {
                seen.live = false
                seen.completed = true
              } else {
                seen.live = false
                const error = event.data
                setState((current) =>
                  current.kind === 'progress'
                    ? {
                        ...current,
                        job: { ...current.job, status: 'failed', error },
                      }
                    : current,
                )
              }
            },
          })
        } catch (error) {
          // The server could not be reached (a restart, say): try again below,
          // as for a dropped stream. Any other refusal is shown.
          if (!(error instanceof ApiError && error.kind === 'network'))
            throw error
          outcome = { kind: 'disconnected' }
        }
        if (outcome.kind === 'aborted') return
        if (seen.completed) {
          if (!(await showReport()))
            setState({
              kind: 'error',
              message: 'The report could not be loaded.',
            })
          return
        }
        if (outcome.kind === 'ended' && !seen.live) return
        // The connection broke while the job was live: a fresh snapshot later.
        await new Promise((resolve) => setTimeout(resolve, reconnectDelayMs))
        if (controller.signal.aborted) return
      }
    },
    [reconnectDelayMs, showReport],
  )

  useEffect(() => {
    let ignore = false
    const load = async () => {
      if (await showReport()) return
      const job = await getSessionJob(sessionId)
      if (ignore) return
      if (job === null) {
        setState({ kind: 'none' })
        return
      }
      setState({ kind: 'progress', jobId: job.id, job: statusOf(job) })
      await follow(job.id)
    }
    load().catch((error: unknown) => {
      if (!ignore)
        setState({
          kind: 'error',
          message: messageOf(error, 'The report could not be loaded.'),
        })
    })
    mounted.current = true
    return () => {
      ignore = true
      mounted.current = false
      stream.current?.abort()
    }
  }, [sessionId, showReport, follow])

  const resume = () => {
    if (state.kind !== 'progress') return
    setResuming(true)
    setResumeError(null)
    resumeJob(state.jobId).then(
      (job) => {
        if (!mounted.current) return
        setResuming(false)
        setState({ kind: 'progress', jobId: job.id, job: statusOf(job) })
        follow(job.id).catch(() => {
          setResumeError('The progress could not be followed. Reload the page.')
        })
      },
      (error: unknown) => {
        if (!mounted.current) return
        setResuming(false)
        setResumeError(messageOf(error, 'The report could not be resumed.'))
      },
    )
  }

  return (
    <div className="report-page">
      {state.kind === 'loading' && <p>Loading the report…</p>}
      {state.kind === 'none' && (
        <p>No report was requested for this interview yet.</p>
      )}
      {state.kind === 'error' && <p role="alert">{state.message}</p>}
      {state.kind === 'progress' && (
        <>
          <ProgressView job={state.job} onResume={resume} resuming={resuming} />
          {resumeError !== null && <p role="alert">{resumeError}</p>}
        </>
      )}
      {state.kind === 'report' && (
        <ReportView report={state.report} onOpenCanvas={setCanvas} />
      )}
      {canvas !== null && (
        <CanvasRevisionViewer
          key={canvas.revision_id}
          sessionId={sessionId}
          evidence={canvas}
          onClose={() => {
            setCanvas(null)
          }}
        />
      )}
    </div>
  )
}
