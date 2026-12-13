import { useEffect, useState } from 'react'
import { type LessonDetail, getLesson } from '../api/interview'
import SafeMarkdown from './SafeMarkdown'

interface Props {
  scenarioId: string
  onBack: () => void
}

/**
 * The static lesson of one scenario (REA-83): a read-only page reached from
 * the scenario picker. The Markdown is our own content, but it goes through
 * the same SafeMarkdown pipeline as model output (M02 D13): no raw HTML, no
 * images, only http, https and mailto links. Lessons never reach the
 * interviewer; this page only shows them.
 */
export default function LessonView({ scenarioId, onBack }: Props) {
  const [lesson, setLesson] = useState<LessonDetail | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    // `ignore` drops the answer if the view changed to another scenario.
    let ignore = false
    getLesson(scenarioId).then(
      (loaded) => {
        if (!ignore) setLesson(loaded)
      },
      () => {
        if (!ignore) setError('The lesson could not be loaded.')
      },
    )
    return () => {
      ignore = true
    }
  }, [scenarioId])

  return (
    <article className="panel lesson" aria-labelledby="lesson-heading">
      <button type="button" className="link" onClick={onBack}>
        Back to scenarios
      </button>
      {error !== null && <p role="alert">{error}</p>}
      {lesson === null && error === null && <p>Loading the lesson…</p>}
      {lesson !== null && (
        <>
          <h2 id="lesson-heading">{lesson.title}</h2>
          <div className="lesson-body">
            <SafeMarkdown>{lesson.markdown}</SafeMarkdown>
          </div>
        </>
      )}
    </article>
  )
}
