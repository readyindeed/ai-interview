import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { CriterionResult, Report } from './api'
import { formatActiveTime, formatScore } from './labels'
import ReportView from './ReportView'

const SESSION = '11111111-1111-4111-8111-111111111111'
const SAID = 'Features first: shorten a link and redirect.'
const INVENTED = 'I would shard the links table by user id'

function criterion(over: Partial<CriterionResult>): CriterionResult {
  return {
    criterion_id: 'requirements',
    title: 'Requirements and scope',
    phase: 'requirements_clarification',
    status: 'scored',
    score: 2,
    weight: 2,
    rationale: 'Named the core features.',
    evidence: [],
    ...over,
  }
}

function report(over: Partial<Report> = {}): Report {
  return {
    id: 'r1',
    job_id: 'j1',
    session_id: SESSION,
    overall_score: null,
    overall_reason: 'insufficient_evidence',
    evaluated_weight_ratio: '0.2857',
    phase_scores: {
      problem_introduction: {
        score: null,
        reason: 'no_criteria',
        evaluated_weight_ratio: null,
      },
      requirements_clarification: {
        score: '55.55',
        reason: null,
        evaluated_weight_ratio: '1.0000',
      },
      deep_dive: {
        score: null,
        reason: 'insufficient_evidence',
        evaluated_weight_ratio: '0.0000',
      },
    },
    criteria: [
      criterion({
        // A model "quote" in Markdown: shown as the evaluator's words, never
        // as a quotation (no blockquote, not in the evidence).
        rationale: `> "${INVENTED}"\n\nSolid start.`,
        evidence: [
          {
            kind: 'message',
            alias: 'M5',
            message_id: 'm5',
            role: 'candidate',
            content: SAID,
          },
          {
            kind: 'canvas_revision',
            alias: 'R1',
            revision_id: 'rev1',
            revision_no: 1,
            node_ids: ['n1'],
            edge_ids: null,
          },
        ],
      }),
      criterion({
        criterion_id: 'capacity',
        title: 'Capacity estimation',
        phase: 'capacity_estimation',
        status: 'not_addressed',
        score: null,
        rationale: 'No estimate.',
      }),
      criterion({
        criterion_id: 'scaling',
        title: 'Scaling',
        phase: 'deep_dive',
        status: 'insufficient_evidence',
        score: null,
        rationale: 'Not reached.',
      }),
    ],
    synthesis: {
      strengths: [
        {
          text: 'You named the **core features** early.',
          criterion_ids: ['requirements'],
          evidence: [],
        },
      ],
      weaknesses: [],
      recommendations: [],
    },
    coverage: {
      coverage: {
        requirements_clarification: {
          'core-features': 'met',
          scale: 'not_met',
        },
      },
      phase_transitions: [
        {
          from_phase: 'requirements_clarification',
          to_phase: 'capacity_estimation',
          exit_reason: 'candidate_request',
          unmet_item_ids: ['scale'],
          active_ms: 451_250,
        },
        {
          from_phase: 'capacity_estimation',
          to_phase: 'completed',
          exit_reason: 'early_finish',
          unmet_item_ids: [],
          // Recorded before REA-144: unknown, never zero.
          active_ms: null,
        },
      ],
      checklist_labels: {
        'core-features': 'Core features',
        scale: 'Expected scale',
      },
    },
    versions: {
      rubric_version: 1,
      prompt_versions: { report_criterion_eval: 'report_criterion_eval@1' },
      workflow_version: 'report@1',
      provider: 'openai',
      quality_model: 'gpt-5.5',
      app_version: '0.1.0',
    },
    usage_totals: {
      input_tokens: 0,
      output_tokens: 0,
      cached_input_tokens: 0,
      estimated_cost_usd: 0,
      incomplete: true,
    },
    created_at: '2026-12-11T10:00:00Z',
    ...over,
  }
}

function show(value: Report = report(), onOpenCanvas = vi.fn()) {
  const view = render(<ReportView report={value} onOpenCanvas={onOpenCanvas} />)
  return { container: view.container, onOpenCanvas }
}

describe('formatScore (D4: 1 decimal, half-up)', () => {
  it.each([
    ['55.55', '55.6'],
    ['55.54', '55.5'],
    ['0.00', '0.0'],
    ['100.00', '100.0'],
    ['70.05', '70.1'],
    ['9.95', '10.0'],
  ])('%s → %s', (stored, shown) => {
    expect(formatScore(stored)).toBe(shown)
  })

  it('null is "Not enough evidence"', () => {
    expect(formatScore(null)).toBe('Not enough evidence')
  })
})

describe('formatActiveTime (REA-144: whole seconds, rounded down)', () => {
  it.each([
    [0, '0 s'],
    [999, '0 s'],
    [45_900, '45 s'],
    [60_000, '1 min 0 s'],
    [451_250, '7 min 31 s'],
    [5_400_000, '90 min 0 s'],
  ])('%d ms → %s', (ms, shown) => {
    expect(formatActiveTime(ms)).toBe(shown)
  })

  it('null is "unknown"', () => {
    expect(formatActiveTime(null)).toBe('unknown')
  })
})

describe('ReportView (M06 D3, D4, D8)', () => {
  it('shows a null overall and phase score as "Not enough evidence"', () => {
    show()
    const overall = screen.getByRole('region', { name: 'Overall score' })
    expect(overall.textContent).toContain('Not enough evidence')
    const phases = screen.getByRole('region', { name: 'Phase scores' })
    const rows = within(phases).getAllByRole('row')
    const text = rows.map((r) => r.textContent)
    expect(text).toContain('Requirements clarification55.6')
    expect(text).toContain('Deep diveNot enough evidence')
    expect(text).toContain('Problem introductionNo criteria in this phase')
  })

  it('gives the two missing-evidence statuses distinct labels', () => {
    show()
    const capacity = screen.getByRole('article', {
      name: 'Capacity estimation',
    })
    const scaling = screen.getByRole('article', { name: 'Scaling' })
    const capacityStatus = within(capacity).getByTestId('criterion-status')
    const scalingStatus = within(scaling).getByTestId('criterion-status')
    expect(capacityStatus.textContent).toBe('Not addressed (counts as 0)')
    expect(scalingStatus.textContent).toBe('Not enough evidence to judge')
    expect(capacityStatus.textContent).not.toBe(scalingStatus.textContent)
    const scored = screen.getByRole('article', {
      name: 'Requirements and scope',
    })
    expect(within(scored).getByTestId('criterion-status').textContent).toBe(
      'Score 2 of 4',
    )
  })

  it('quotes only stored messages, as plain text', () => {
    const { container } = show()
    const quotes = Array.from(
      container.querySelectorAll('blockquote.evidence-quote'),
    )
    expect(quotes.map((q) => q.textContent)).toEqual([SAID])
    // The model's own "quote" is shown as its words, never as a quotation.
    expect(container.querySelectorAll('blockquote')).toHaveLength(1)
    expect(container.textContent).toContain(INVENTED)
    const article = screen.getByRole('article', {
      name: 'Requirements and scope',
    })
    expect(within(article).getByText(/You said \(M5\)/)).toBeTruthy()
  })

  it('opens canvas evidence through its handler', () => {
    const { onOpenCanvas } = show()
    screen.getByRole('button', { name: 'Open canvas revision 1' }).click()
    expect(onOpenCanvas).toHaveBeenCalledWith({
      kind: 'canvas_revision',
      alias: 'R1',
      revision_id: 'rev1',
      revision_no: 1,
      node_ids: ['n1'],
      edge_ids: null,
    })
  })

  it('renders synthesis Markdown, and coverage as its own section', () => {
    const { container } = show()
    const strengths = screen.getByRole('region', { name: 'Strengths' })
    expect(strengths.querySelector('strong')?.textContent).toBe('core features')
    const coverage = screen.getByRole('region', { name: 'Coverage' })
    expect(coverage.textContent).toContain('Core features: met')
    expect(coverage.textContent).toContain('Expected scale: not met')
    expect(coverage.textContent).toContain('moved on at your request')
    expect(coverage.textContent).toContain('Unmet: Expected scale')
    // REA-144: each phase's active time, or "unknown" for an older session.
    const ended = within(coverage).getAllByRole('listitem').slice(-2)
    expect(ended[0].textContent).toContain('Active time: 7 min 31 s')
    expect(ended[1].textContent).toContain('Active time: unknown')
    expect(coverage.textContent).toMatch(/not a score/)
    expect(container.textContent).toContain('report@1')
    expect(container.textContent).toContain('gpt-5.5')
  })

  it('renders no script, javascript: link or remote image from synthesis text', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const hostile =
      'Hi <script>window.__pwned = 1</script> ' +
      '[click](javascript:alert(1)) ![x](https://evil.example/p.png) ' +
      '<img src="https://evil.example/q.png">'
    const { container } = show(
      report({
        synthesis: {
          strengths: [{ text: hostile, criterion_ids: ['x'], evidence: [] }],
          weaknesses: [{ text: hostile, criterion_ids: ['x'], evidence: [] }],
          recommendations: [],
        },
        criteria: [criterion({ rationale: hostile })],
      }),
    )
    expect(container.querySelectorAll('script, img, iframe')).toHaveLength(0)
    for (const link of Array.from(container.querySelectorAll('a'))) {
      expect(link.getAttribute('href') ?? '').not.toMatch(/javascript:/i)
    }
    expect(container.innerHTML).not.toContain('evil.example')
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    expect(fetchSpy).not.toHaveBeenCalled()
    fetchSpy.mockRestore()
  })

  it('shows an alias cited twice twice, without a React key clash', () => {
    const errors = vi
      .spyOn(console, 'error')
      .mockImplementation(() => undefined)
    const cited = {
      kind: 'message' as const,
      alias: 'M5',
      message_id: 'm5',
      role: 'candidate',
      content: SAID,
    }
    try {
      show(report({ criteria: [criterion({ evidence: [cited, cited] })] }))
      expect(
        document.querySelectorAll('blockquote.evidence-quote'),
      ).toHaveLength(2)
      expect(errors).not.toHaveBeenCalled()
    } finally {
      errors.mockRestore()
    }
  })
})
