import { useEffect, useState } from 'react'
import { ApiError } from '../api/http'
import { type SessionListItem, listSessions } from '../api/interview'
import DebugTracingSettings from '../components/DebugTracingSettings'
import {
  formatCost,
  formatKnown,
  formatTokens,
  formatTotal,
} from '../components/usageFormat'
import type { UsageTotals } from '../api/interview'
import {
  type CallNode,
  type ExecutionDetail,
  type ReportJobDetail,
  type SessionTree,
  deleteSessionTraces,
  getExecution,
  getReportJob,
  getSessionExecutions,
} from './api'

// The Execution Inspector (M07 D9, A7; REA-93): what the workflow did, per
// session. Three views, chosen with plain React state (no router, M00 D4):
// the list of sessions, one session's tree, one execution. It only reads,
// except for the M03 trace controls. Named `ExecutionInspector` because
// `canvas/Inspector.tsx` is the canvas node inspector.
//
// Every value comes from the server as it was stored. A `null` number is
// unknown and reads "unknown", never 0 (M01 D13). JSON documents are shown as
// text in <pre>: React escapes it, nothing is rendered as HTML.

export type InspectorView =
  | { kind: 'list' }
  | { kind: 'session'; sessionId: string }
  | { kind: 'execution'; sessionId: string; executionId: string }

interface Props {
  /** Where to start: the list, or one session (from the history or the header). */
  initial: InspectorView
  /** Leaves the inspector. */
  onClose: () => void
}

function errorText(caught: unknown): string {
  if (caught instanceof ApiError && caught.kind === 'http')
    return caught.message
  return 'The inspector could not load this. Try again.'
}

const ms = (value: number) => `${String(Math.round(value))} ms`
const known = (value: number | null) => formatKnown(value, formatTokens)
const text = (value: string | null) => value ?? 'unknown'

function usageLine(u: UsageTotals): string {
  const cost = formatTotal(u.estimated_cost_usd, u.incomplete, formatCost)
  const input = formatTotal(u.input_tokens, u.incomplete, formatTokens)
  const output = formatTotal(u.output_tokens, u.incomplete, formatTokens)
  return `Cost ${cost}, input tokens ${input}, output tokens ${output}`
}

/** What `useLoad` has: nothing yet, an error text, or the value. */
type Loaded<T> =
  | { status: 'loading' }
  | { status: 'error'; error: string }
  | { status: 'ok'; value: T }

/**
 * Loads with `load` whenever `key` changes. A late answer for an older key is
 * dropped (the `ignore` flag, as in SessionHistory), so a quick switch between
 * sessions never shows the previous one.
 */
function useLoad<T>(key: string, load: () => Promise<T>): Loaded<T> {
  const [state, setState] = useState<{ key: string; loaded: Loaded<T> }>({
    key,
    loaded: { status: 'loading' },
  })
  useEffect(() => {
    let ignore = false
    load().then(
      (value) => {
        if (!ignore) setState({ key, loaded: { status: 'ok', value } })
      },
      (caught: unknown) => {
        if (!ignore)
          setState({
            key,
            loaded: { status: 'error', error: errorText(caught) },
          })
      },
    )
    return () => {
      ignore = true
    }
    // `load` is rebuilt every render; `key` says what it loads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return state.key === key ? state.loaded : { status: 'loading' }
}

export default function ExecutionInspector({ initial, onClose }: Props) {
  const [view, setView] = useState<InspectorView>(initial)
  return (
    <section className="inspector" aria-labelledby="inspector-title">
      <h2 id="inspector-title">Execution inspector</h2>
      <p>
        <button type="button" className="link" onClick={onClose}>
          Close inspector
        </button>
        {view.kind !== 'list' && (
          <>
            {' '}
            <button
              type="button"
              className="link"
              onClick={() => {
                setView({ kind: 'list' })
              }}
            >
              All sessions
            </button>
          </>
        )}
        {view.kind === 'execution' && (
          <>
            {' '}
            <button
              type="button"
              className="link"
              onClick={() => {
                setView({ kind: 'session', sessionId: view.sessionId })
              }}
            >
              Back to session
            </button>
          </>
        )}
      </p>
      {view.kind === 'list' ? (
        <SessionList
          onOpen={(sessionId) => {
            setView({ kind: 'session', sessionId })
          }}
        />
      ) : view.kind === 'session' ? (
        <SessionDetail
          key={view.sessionId}
          sessionId={view.sessionId}
          onOpenExecution={(executionId) => {
            setView({ ...view, kind: 'execution', executionId })
          }}
        />
      ) : (
        <ExecutionView key={view.executionId} executionId={view.executionId} />
      )}
    </section>
  )
}

// --- The list ---------------------------------------------------------------------

function SessionList({ onOpen }: { onOpen: (sessionId: string) => void }) {
  // The REA-88 history list, unchanged: it has the totals; the exact call
  // count is in each session's detail.
  const loaded = useLoad('sessions', () => listSessions())
  return (
    <>
      <p className="warning">Full traces store your interview text locally.</p>
      <DebugTracingSettings />
      <h3>Sessions</h3>
      {loaded.status === 'loading' && <p>Loading…</p>}
      {loaded.status === 'error' && <p role="alert">{loaded.error}</p>}
      {loaded.status === 'ok' && loaded.value.items.length === 0 && (
        <p>No interviews yet.</p>
      )}
      {loaded.status === 'ok' && loaded.value.items.length > 0 && (
        <table>
          <thead>
            <tr>
              <th scope="col">Session</th>
              <th scope="col">Provider</th>
              <th scope="col">Status</th>
              <th scope="col">Usage</th>
              <th scope="col">
                <span className="visually-hidden">Open</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {loaded.value.items.map((item: SessionListItem) => (
              <tr key={item.id} data-session-id={item.id}>
                <td>{item.scenario_title ?? item.scenario_id}</td>
                <td>{item.provider}</td>
                <td>{item.status}</td>
                <td>{usageLine(item.usage_totals)}</td>
                <td>
                  <button
                    type="button"
                    className="link"
                    onClick={() => {
                      onOpen(item.id)
                    }}
                  >
                    Inspect {item.id}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  )
}

// --- One session ------------------------------------------------------------------

function CallTable({
  calls,
  onOpen,
}: {
  calls: CallNode[]
  onOpen: (executionId: string) => void
}) {
  if (calls.length === 0) return <p>No calls.</p>
  return (
    <table className="inspector-calls">
      <thead>
        <tr>
          <th scope="col">Task</th>
          <th scope="col">Profile</th>
          <th scope="col">Attempt</th>
          <th scope="col">Status</th>
          <th scope="col">Tokens in / out</th>
          <th scope="col">Cost</th>
          <th scope="col">Latency</th>
          <th scope="col">Tools</th>
          <th scope="col">
            <span className="visually-hidden">Open</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {calls.map((call) => (
          <tr key={call.id} data-execution-id={call.id}>
            <td>{call.task}</td>
            <td>{call.profile}</td>
            <td>{call.attempt}</td>
            <td>
              {call.status}
              {call.error_code !== null && ` (${call.error_code})`}
            </td>
            <td>
              {known(call.input_tokens)} / {known(call.output_tokens)}
            </td>
            <td>{formatKnown(call.estimated_cost_usd, formatCost)}</td>
            <td>{formatKnown(call.latency_ms, ms)}</td>
            <td>
              {call.tool_executions
                .map((t) => `${t.tool_name} (${t.status})`)
                .join(', ') || '—'}
            </td>
            <td>
              <button
                type="button"
                className="link"
                onClick={() => {
                  onOpen(call.id)
                }}
              >
                Open {call.task} call
              </button>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ReportJobTotals({ jobId }: { jobId: string }) {
  const loaded = useLoad<ReportJobDetail>(jobId, () => getReportJob(jobId))
  if (loaded.status === 'loading') return <p>Loading job totals…</p>
  if (loaded.status === 'error') return <p role="alert">{loaded.error}</p>
  return <p>Job usage: {usageLine(loaded.value.usage_totals)}</p>
}

function SessionDetail({
  sessionId,
  onOpenExecution,
}: {
  sessionId: string
  onOpenExecution: (executionId: string) => void
}) {
  const loaded = useLoad<SessionTree>(sessionId, () =>
    getSessionExecutions(sessionId),
  )
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleted, setDeleted] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)

  async function deleteTraces() {
    setConfirming(false)
    setDeleting(true)
    setDeleteError(null)
    try {
      await deleteSessionTraces(sessionId)
      setDeleted(true)
    } catch (caught) {
      setDeleteError(errorText(caught))
    } finally {
      setDeleting(false)
    }
  }

  if (loaded.status === 'loading') return <p>Loading…</p>
  if (loaded.status === 'error') return <p role="alert">{loaded.error}</p>
  const tree = loaded.value

  return (
    <div aria-label="Session executions">
      <h3>
        Session {tree.session.scenario_id} · {tree.session.provider} ·{' '}
        {tree.session.status}
      </h3>
      <p>
        Calls: <strong data-testid="call-count">{tree.call_count}</strong> ·{' '}
        {usageLine(tree.usage_totals)}
      </p>

      <div className="debug">
        <p className="warning">
          Full traces store your interview text locally.
        </p>
        <button
          type="button"
          disabled={deleting || confirming}
          onClick={() => {
            setDeleted(false)
            setConfirming(true)
          }}
        >
          Delete traces for this session
        </button>
        {confirming && (
          <div
            className="confirm"
            role="dialog"
            aria-labelledby="inspector-delete-title"
          >
            <h4 id="inspector-delete-title">
              Delete this session&apos;s debug traces?
            </h4>
            <p>
              Only debug traces are deleted. Messages, calls, reports and the
              canvas are kept.
            </p>
            <button type="button" onClick={() => void deleteTraces()}>
              Delete session traces
            </button>
            <button
              type="button"
              onClick={() => {
                setConfirming(false)
              }}
            >
              Cancel
            </button>
          </div>
        )}
        {deleted && (
          <p role="status">This session&apos;s debug traces were deleted.</p>
        )}
        {deleteError !== null && <p role="alert">{deleteError}</p>}
      </div>

      <h4>Turns</h4>
      {tree.turns.length === 0 && <p>No turns.</p>}
      {tree.turns.map((turn) => (
        <details key={turn.id} data-turn-id={turn.id}>
          <summary>
            Turn {turn.seq} · {turn.phase_at_start ?? 'unknown phase'} ·{' '}
            {turn.status}
            {turn.error_code !== null && ` (${turn.error_code})`} · attempts{' '}
            {turn.attempt_count} · {turn.calls.length} calls
          </summary>
          <CallTable calls={turn.calls} onOpen={onOpenExecution} />
          {turn.committed_decision !== null && (
            <details>
              <summary>Committed turn decision</summary>
              <pre>{JSON.stringify(turn.committed_decision, null, 2)}</pre>
            </details>
          )}
        </details>
      ))}

      <h4>Phase summaries</h4>
      {tree.phase_summaries.length === 0 ? (
        <p>No phase summaries.</p>
      ) : (
        <ul>
          {tree.phase_summaries.map(
            ({ id, phase, prompt_version, llm_call_id }) => (
              <li key={id}>
                {phase} · {prompt_version}
                {llm_call_id !== null && (
                  <>
                    {' '}
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        onOpenExecution(llm_call_id)
                      }}
                    >
                      Open summary call
                    </button>
                  </>
                )}
              </li>
            ),
          )}
        </ul>
      )}

      <h4>Report jobs</h4>
      {tree.report_jobs.length === 0 && <p>No report jobs.</p>}
      {tree.report_jobs.map((job) => (
        <details key={job.id} data-report-job-id={job.id}>
          <summary>
            Report job · {job.status}
            {job.error_code !== null && ` (${job.error_code})`} · attempt{' '}
            {job.attempt} · {job.call_count} calls
          </summary>
          <p>
            {job.quality_model} · started {text(job.started_at)} · finished{' '}
            {text(job.finished_at)}
          </p>
          <ReportJobTotals jobId={job.id} />
          {job.attempts.map((attempt, index) => (
            <div key={attempt.parent_execution_id ?? `none-${String(index)}`}>
              <h5>Job attempt {index + 1}</h5>
              <CallTable calls={attempt.calls} onOpen={onOpenExecution} />
            </div>
          ))}
        </details>
      ))}

      {tree.other_calls.length > 0 && (
        <>
          <h4>Other calls</h4>
          <CallTable calls={tree.other_calls} onOpen={onOpenExecution} />
        </>
      )}
    </div>
  )
}

// --- One execution ----------------------------------------------------------------

function compressionOf(meta: Record<string, unknown> | null): {
  items: unknown[]
  events: unknown[]
} {
  if (meta === null) return { items: [], events: [] }
  const items = Array.isArray(meta.items)
    ? meta.items.filter(
        (item) =>
          typeof item === 'object' &&
          item !== null &&
          (item as { action?: unknown }).action !== 'kept',
      )
    : []
  const events = Array.isArray(meta.events) ? meta.events : []
  return { items, events }
}

function ExecutionView({ executionId }: { executionId: string }) {
  const loaded = useLoad<ExecutionDetail>(executionId, () =>
    getExecution(executionId),
  )
  if (loaded.status === 'loading') return <p>Loading…</p>
  if (loaded.status === 'error') return <p role="alert">{loaded.error}</p>
  const detail = loaded.value
  const call = detail.call
  const rows: [string, string][] = [
    ['Task', call.task],
    ['Profile', call.profile],
    ['Provider', call.provider],
    ['Model requested', call.model_requested],
    ['Model reported', text(call.model_reported)],
    [
      'Prompt',
      `${call.prompt_id} ${call.prompt_version} ${text(call.prompt_sha256)}`,
    ],
    ['Attempt', String(call.attempt)],
    ['Status', call.status],
    ['Error code', call.error_code ?? '—'],
    ['Input tokens', known(call.input_tokens)],
    ['Output tokens', known(call.output_tokens)],
    ['Cached input tokens', known(call.cached_input_tokens)],
    ['Reasoning tokens', known(call.reasoning_tokens)],
    ['Estimated cost', formatKnown(call.estimated_cost_usd, formatCost)],
    ['Pricing source', text(call.pricing_source)],
    ['Time to first token', formatKnown(call.ttft_ms, ms)],
    ['Latency', formatKnown(call.latency_ms, ms)],
    ['Started', call.started_at],
  ]
  const compression = compressionOf(detail.context_meta)

  return (
    <div aria-label="Execution detail">
      <h3>
        {call.task} call {call.id}
      </h3>
      <table>
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <th scope="row">{label}</th>
              <td>{value}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h4>Tool executions</h4>
      {call.tool_executions.length === 0 ? (
        <p>No tool executions.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th scope="col">Tool</th>
              <th scope="col">Iteration</th>
              <th scope="col">Status</th>
              <th scope="col">Duration</th>
              <th scope="col">Result metadata</th>
            </tr>
          </thead>
          <tbody>
            {call.tool_executions.map((tool) => (
              <tr key={tool.id}>
                <td>{tool.tool_name}</td>
                <td>
                  {tool.iteration}.{tool.sequence}
                </td>
                <td>{tool.status}</td>
                <td>{formatKnown(tool.duration_ms, ms)}</td>
                <td>
                  <pre>{JSON.stringify(tool.result_meta, null, 2)}</pre>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {call.tool_executions.length > 0 && detail.traces.length === 0 && (
        <p>Tool arguments: unknown (stored only in debug traces).</p>
      )}

      {detail.committed_turn_decision !== null && (
        <>
          <h4>Committed turn decision</h4>
          <p>The decision the turn committed; this call produced it.</p>
          <pre>{JSON.stringify(detail.committed_turn_decision, null, 2)}</pre>
        </>
      )}

      <h4>Context compression</h4>
      {detail.context_meta === null ? (
        <p>No context record.</p>
      ) : compression.items.length === 0 && compression.events.length === 0 ? (
        <p>Nothing was compressed.</p>
      ) : (
        <pre>{JSON.stringify(compression, null, 2)}</pre>
      )}

      <h4>Debug traces</h4>
      {detail.traces_note !== null && <p>{detail.traces_note}</p>}
      {detail.traces.length === 0 && detail.traces_note === null && (
        <p>No debug traces for this call.</p>
      )}
      {detail.traces.map((trace) => (
        <details key={trace.id} data-trace-kind={trace.kind}>
          <summary>
            {trace.kind} · {formatTokens(trace.payload_bytes)} bytes
            {trace.truncated && ' (truncated)'}
          </summary>
          <pre>{JSON.stringify(trace.payload, null, 2)}</pre>
        </details>
      ))}
    </div>
  )
}
