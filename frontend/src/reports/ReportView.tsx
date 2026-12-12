import type { InterviewPhase } from '../api/interview'
import { EXIT_REASON_TEXT, PHASE_LABELS } from '../components/phaseLabels'
import SafeMarkdown from '../components/SafeMarkdown'
import UsageDisplay from '../components/UsageDisplay'
import type {
  CanvasEvidence,
  CriterionResult,
  Evidence,
  Report,
  SynthesisItem,
} from './api'
import {
  COVERAGE_TEXT,
  criterionStatusText,
  formatActiveTime,
  formatScore,
  phaseScoreText,
  speakerOf,
} from './labels'

interface Props {
  report: Report
  onOpenCanvas: (evidence: CanvasEvidence) => void
}

const PHASES = Object.keys(PHASE_LABELS) as InterviewPhase[]

/**
 * A finished report (M06 D3–D5, D8).
 *
 * Two kinds of text, kept apart on purpose:
 * - **Quotations** are stored messages the server resolved (`evidence`), shown
 *   as plain text in `blockquote.evidence-quote`. Nothing else is a quotation.
 * - **Model text** (rationales, synthesis) goes through `SafeMarkdown` with
 *   `plainQuotes`, so a model "quoting" the candidate never looks like one.
 *
 * Coverage is its own section and never a score (D5). Each phase exit also shows
 * the phase's active time, or "unknown" (REA-144); it is not a score either.
 */
export default function ReportView({ report, onOpenCanvas }: Props) {
  const labels = report.coverage.checklist_labels
  const label = (id: string) => labels[id] ?? id
  return (
    <div className="report">
      <section aria-labelledby="overall-title">
        <h2 id="overall-title">Overall score</h2>
        <p className="report-score">{formatScore(report.overall_score)}</p>
        <p>
          Out of 100, over the criteria that could be judged. Phases the
          interview did not reach are left out, not counted as zero.
        </p>
      </section>

      <section aria-labelledby="phase-scores-title">
        <h2 id="phase-scores-title">Phase scores</h2>
        <table>
          <tbody>
            {PHASES.map((phase) => (
              <tr key={phase}>
                <th scope="row">{PHASE_LABELS[phase]}</th>
                <td>{phaseScoreText(report.phase_scores[phase])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section aria-labelledby="criteria-title">
        <h2 id="criteria-title">Criteria</h2>
        {report.criteria.map((criterion) => (
          <Criterion
            key={criterion.criterion_id}
            criterion={criterion}
            onOpenCanvas={onOpenCanvas}
          />
        ))}
      </section>

      <Synthesis
        title="Strengths"
        items={report.synthesis.strengths}
        onOpenCanvas={onOpenCanvas}
      />
      <Synthesis
        title="Weaknesses"
        items={report.synthesis.weaknesses}
        onOpenCanvas={onOpenCanvas}
      />
      <Synthesis
        title="Recommendations"
        items={report.synthesis.recommendations}
        onOpenCanvas={onOpenCanvas}
      />

      <section aria-labelledby="coverage-title">
        <h2 id="coverage-title">Coverage</h2>
        <p>
          Which checklist topics came up, and how each phase ended. This is not
          a score.
        </p>
        {PHASES.filter((p) => report.coverage.coverage[p] !== undefined).map(
          (phase) => (
            <div key={phase}>
              <h3>{PHASE_LABELS[phase]}</h3>
              <ul>
                {Object.entries(report.coverage.coverage[phase] ?? {}).map(
                  ([id, status]) => (
                    <li key={id}>{`${label(id)}: ${COVERAGE_TEXT[status]}`}</li>
                  ),
                )}
              </ul>
            </div>
          ),
        )}
        <h3>How each phase ended</h3>
        <ul>
          {report.coverage.phase_transitions.map((exit) => (
            <li key={exit.from_phase}>
              {`${PHASE_LABELS[exit.from_phase]}: ${EXIT_REASON_TEXT[exit.exit_reason]}`}
              {exit.unmet_item_ids.length > 0 &&
                `. Unmet: ${exit.unmet_item_ids.map(label).join(', ')}`}
              {`. Active time: ${formatActiveTime(exit.active_ms)}`}
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="report-about-title">
        <h2 id="report-about-title">About this report</h2>
        <dl>
          <dt>Provider and model</dt>
          <dd>{`${report.versions.provider}, ${report.versions.quality_model}`}</dd>
          <dt>Rubric version</dt>
          <dd>{report.versions.rubric_version}</dd>
          <dt>Workflow</dt>
          <dd>{report.versions.workflow_version}</dd>
          <dt>Prompts</dt>
          <dd>{Object.values(report.versions.prompt_versions).join(', ')}</dd>
          <dt>App version</dt>
          <dd>{report.versions.app_version}</dd>
        </dl>
        <UsageDisplay totals={report.usage_totals} lastCall={null} />
      </section>
    </div>
  )
}

function Criterion({
  criterion,
  onOpenCanvas,
}: {
  criterion: CriterionResult
  onOpenCanvas: Props['onOpenCanvas']
}) {
  const titleId = `criterion-${criterion.criterion_id}`
  return (
    <article className="criterion" aria-labelledby={titleId}>
      <h3 id={titleId}>{criterion.title}</h3>
      <p>
        {PHASE_LABELS[criterion.phase]} · weight {criterion.weight} ·{' '}
        <span data-testid="criterion-status" data-status={criterion.status}>
          {criterionStatusText(criterion.status, criterion.score)}
        </span>
      </p>
      <div className="rationale">
        <SafeMarkdown plainQuotes>{criterion.rationale}</SafeMarkdown>
      </div>
      <EvidenceList evidence={criterion.evidence} onOpenCanvas={onOpenCanvas} />
    </article>
  )
}

function Synthesis({
  title,
  items,
  onOpenCanvas,
}: {
  title: string
  items: SynthesisItem[]
  onOpenCanvas: Props['onOpenCanvas']
}) {
  const id = `synthesis-${title.toLowerCase()}`
  return (
    <section aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      {items.length === 0 ? (
        <p>None.</p>
      ) : (
        <ul>
          {items.map((item, index) => (
            <li key={index}>
              <SafeMarkdown plainQuotes>{item.text}</SafeMarkdown>
              <EvidenceList
                evidence={item.evidence}
                onOpenCanvas={onOpenCanvas}
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function EvidenceList({
  evidence,
  onOpenCanvas,
}: {
  evidence: Evidence[]
  onOpenCanvas: Props['onOpenCanvas']
}) {
  if (evidence.length === 0) return null
  return (
    <ul className="evidence">
      {/* The model may cite an alias twice; the position keeps keys unique. */}
      {evidence.map((item, index) => (
        <li key={`${item.alias}-${String(index)}`}>
          {item.kind === 'message' ? (
            <figure>
              <figcaption>{`${speakerOf(item.role)} (${item.alias}):`}</figcaption>
              {/* Plain text from the stored message: never Markdown, never model text. */}
              <blockquote className="evidence-quote">{item.content}</blockquote>
            </figure>
          ) : (
            <button
              type="button"
              className="link"
              onClick={() => {
                onOpenCanvas(item)
              }}
            >
              {`Open canvas revision ${String(item.revision_no)}`}
            </button>
          )}
        </li>
      ))}
    </ul>
  )
}
