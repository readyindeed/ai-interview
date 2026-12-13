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
  /** Opens the read-only lesson of the selected scenario (REA-83). */
  onOpenLesson: (id: string) => void
}

export default function ScenarioPicker({
  selectedId,
  onSelect,
  onOpenLesson,
}: Props) {
  const [scenarios, setScenarios] = useState<ScenarioSummary[] | null>(null)
  const [detail, setDetail] = useState<ScenarioDetail | null>(null)
  // Two separate errors: a failed problem load must not hide, or outlive, the list.
  const [listError, setListError] = useState<string | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)

  useEffect(() => {
    getScenarios().then(setScenarios, () => {
      setListError('The scenarios could not be loaded.')
    })
  }, [])

  useEffect(() => {
    if (selectedId === null) return
    // `ignore` drops the answer for a selection that is no longer current.
    let ignore = false
    getScenario(selectedId).then(
      (loaded) => {
        if (ignore) return
        setDetail(loaded)
        setDetailError(null)
      },
      () => {
        if (!ignore) setDetailError('The scenario could not be loaded.')
      },
    )
    return () => {
      ignore = true
    }
  }, [selectedId])

  return (
    <section className="panel" aria-labelledby="scenario-heading">
      <h2 id="scenario-heading">1. Scenario</h2>
      {listError !== null && <p role="alert">{listError}</p>}
      {detailError !== null && <p role="alert">{detailError}</p>}
      {scenarios === null && listError === null && <p>Loading scenarios…</p>}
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
      {selectedId !== null && (
        <button
          type="button"
          className="link"
          onClick={() => {
            onOpenLesson(selectedId)
          }}
        >
          Read the lesson
        </button>
      )}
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
