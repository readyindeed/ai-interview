import { useEffect, useState } from 'react'
import {
  type ScenarioDetail,
  type ScenarioSummary,
  getScenario,
  getScenarios,
} from '../api/interview'

interface Props {
  selectedId: string | null
  onSelect: (id: string) => void
}

export default function ScenarioPicker({ selectedId, onSelect }: Props) {
  const [scenarios, setScenarios] = useState<ScenarioSummary[] | null>(null)
  const [detail, setDetail] = useState<ScenarioDetail | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    getScenarios().then(setScenarios, () => {
      setError('The scenarios could not be loaded.')
    })
  }, [])

  useEffect(() => {
    if (selectedId === null) return
    // `ignore` drops the answer for a selection that is no longer current.
    let ignore = false
    getScenario(selectedId).then(
      (loaded) => {
        if (!ignore) setDetail(loaded)
      },
      () => {
        if (!ignore) setError('The scenario could not be loaded.')
      },
    )
    return () => {
      ignore = true
    }
  }, [selectedId])

  return (
    <section className="panel" aria-labelledby="scenario-heading">
      <h2 id="scenario-heading">1. Scenario</h2>
      {error !== null && <p role="alert">{error}</p>}
      {scenarios === null && error === null && <p>Loading scenarios…</p>}
      {scenarios?.map((scenario) => (
        <label key={scenario.id} className="choice">
          <input
            type="radio"
            name="scenario"
            checked={scenario.id === selectedId}
            onChange={() => {
              onSelect(scenario.id)
            }}
          />
          <span>
            <strong>{scenario.title}</strong> {scenario.summary}
          </span>
        </label>
      ))}
      {detail !== null && detail.id === selectedId && (
        // The problem is Markdown, shown as plain text in this slice (no
        // Markdown rendering yet); pre-wrap keeps its line breaks.
        <div
          className="problem message-text"
          role="region"
          aria-label="Problem"
        >
          {detail.problem_markdown}
        </div>
      )}
    </section>
  )
}
