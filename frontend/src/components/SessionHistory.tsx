import { useEffect, useRef, useState } from 'react'
import {
  type ReportJobStatus,
  type SessionListItem,
  listSessions,
} from '../api/interview'
import { phaseLabel } from './phaseLabels'
import { formatCost, formatTokens, formatTotal } from './usageFormat'

interface Props {
  /** Opens the session's chat (`#/session/<id>`). */
  onOpenSession: (sessionId: string) => void
  /** Opens the session's report view (`#/session/<id>/report`). */
  onOpenReport: (sessionId: string) => void
  /** Opens the session in the Execution Inspector (REA-93). */
  onInspect?: (sessionId: string) => void
}

const date = new Intl.DateTimeFormat('en-US', {
  dateStyle: 'medium',
  timeStyle: 'short',
})

const REPORT_TEXT: Record<ReportJobStatus, string> = {
  pending: 'Report in progress',
  running: 'Report in progress',
  completed: 'Report ready',
  failed: 'Report failed',
  interrupted: 'Report interrupted',
}

function statusText(item: SessionListItem): string {
  if (item.status === 'completed') {
    return item.completion_kind === 'early_finish'
      ? 'Finished early'
      : 'Completed'
  }
  const phase = phaseLabel(item.current_phase)
  return item.status === 'paused' ? `Paused: ${phase}` : `In progress: ${phase}`
}

function usageText({ usage_totals: u }: SessionListItem): string {
  const cost = formatTotal(u.estimated_cost_usd, u.incomplete, formatCost)
  const tokens = formatTotal(
    u.input_tokens + u.output_tokens,
    u.incomplete,
    formatTokens,
  )
  return `Cost ${cost}, tokens ${tokens}`
}

interface Loaded {
  items: SessionListItem[]
  nextCursor: string | null
}

const LOAD_ERROR = 'The past interviews could not be loaded.'

/**
 * Every past session, newest first (REA-88), with links to the chat and to
 * the report. A UI list only: nothing in it is ever given to a model, and a
 * new session starts without any of it (M07 A11).
 */
export default function SessionHistory({
  onOpenSession,
  onOpenReport,
  onInspect,
}: Props) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  // For "Load more" only: false once the section is gone.
  const aliveRef = useRef(true)

  useEffect(() => {
    aliveRef.current = true
    // One flag per run of this effect, as in ReportHistory. StrictMode runs
    // the effect, cleans it up and runs it again: a shared ref would be true
    // again by the time the first run's late answer arrives, and that answer
    // would replace the newer one. This run's own flag stays false.
    let ignore = false
    listSessions().then(
      (page) => {
        if (!ignore)
          setLoaded({ items: page.items, nextCursor: page.next_cursor })
      },
      () => {
        if (!ignore) setError(LOAD_ERROR)
      },
    )
    return () => {
      ignore = true
      aliveRef.current = false
    }
  }, [])

  async function loadMore() {
    if (loaded?.nextCursor == null) return
    setLoadingMore(true)
    setError(null)
    try {
      const page = await listSessions(loaded.nextCursor)
      if (!aliveRef.current) return
      // A functional update: it appends to the list as it is now.
      setLoaded((current) => ({
        items: [...(current?.items ?? []), ...page.items],
        nextCursor: page.next_cursor,
      }))
    } catch {
      if (aliveRef.current) setError(LOAD_ERROR)
    } finally {
      if (aliveRef.current) setLoadingMore(false)
    }
  }

  return (
    <section
      className="session-history"
      aria-labelledby="session-history-title"
    >
      <h2 id="session-history-title">Past interviews</h2>
      {error !== null && <p role="alert">{error}</p>}
      {loaded?.items.length === 0 && <p>No interviews yet.</p>}
      {loaded !== null && loaded.items.length > 0 && (
        <ul>
          {loaded.items.map((item) => {
            const title = item.scenario_title ?? item.scenario_id
            const when = date.format(new Date(item.created_at))
            return (
              <li
                key={item.id}
                aria-label={`${title}, ${when}`}
                data-session-id={item.id}
              >
                <p>
                  <strong>{title}</strong> · {when} · {item.provider}
                </p>
                <p>
                  {statusText(item)} ·{' '}
                  {item.report_status === null
                    ? 'No report'
                    : REPORT_TEXT[item.report_status]}{' '}
                  · {usageText(item)}
                </p>
                {/* The approved indicator (REA-88), as in the chat's usage panel. */}
                {item.usage_totals.incomplete && (
                  <p className="usage-note">Some usage unknown.</p>
                )}
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    onOpenSession(item.id)
                  }}
                >
                  Open interview
                </button>
                {onInspect !== undefined && (
                  <>
                    {' '}
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        onInspect(item.id)
                      }}
                    >
                      Inspect executions
                    </button>
                  </>
                )}
                {item.report_status !== null && (
                  <>
                    {' '}
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        onOpenReport(item.id)
                      }}
                    >
                      Open report
                    </button>
                  </>
                )}
              </li>
            )
          })}
        </ul>
      )}
      {loaded?.nextCursor != null && (
        <button
          type="button"
          disabled={loadingMore}
          onClick={() => void loadMore()}
        >
          Load more
        </button>
      )}
    </section>
  )
}
