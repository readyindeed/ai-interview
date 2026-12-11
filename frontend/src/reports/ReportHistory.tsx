import { useEffect, useState } from 'react'
import { type ReportListItem, listReports } from './api'
import { formatScore } from './labels'

interface Props {
  scenarioId: string | null
  onOpen: (sessionId: string) => void
}

const date = new Intl.DateTimeFormat('en-US', {
  dateStyle: 'medium',
  timeStyle: 'short',
})

/**
 * The reports of the chosen scenario, newest first (M06 D8). Read from SQL only;
 * no report or history data is ever given to a model (D15).
 */
export default function ReportHistory({ scenarioId, onOpen }: Props) {
  const [loaded, setLoaded] = useState<{
    scenarioId: string
    rows: ReportListItem[] | null
    error: string | null
  } | null>(null)

  useEffect(() => {
    if (scenarioId === null) return
    let ignore = false
    listReports(scenarioId).then(
      (rows) => {
        if (!ignore) setLoaded({ scenarioId, rows, error: null })
      },
      () => {
        if (!ignore)
          setLoaded({
            scenarioId,
            rows: null,
            error: 'The past reports could not be loaded.',
          })
      },
    )
    return () => {
      ignore = true
    }
  }, [scenarioId])

  if (scenarioId === null) return null
  const current = loaded?.scenarioId === scenarioId ? loaded : null
  return (
    <section className="report-history" aria-labelledby="report-history-title">
      <h2 id="report-history-title">Past reports</h2>
      {current?.error != null && <p role="alert">{current.error}</p>}
      {current?.rows?.length === 0 && <p>No reports for this scenario yet.</p>}
      {current?.rows != null && current.rows.length > 0 && (
        <ul>
          {current.rows.map((row) => (
            <li key={row.report_id}>
              <button
                type="button"
                className="link"
                onClick={() => {
                  onOpen(row.session_id)
                }}
              >
                {`Report of ${date.format(new Date(row.created_at))}: ${formatScore(row.overall_score)}`}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
