import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { CallUsage, UsageTotals } from '../api/interview'
import UsageDisplay from './UsageDisplay'

const KNOWN: UsageTotals = {
  input_tokens: 1200,
  output_tokens: 300,
  cached_input_tokens: 0,
  estimated_cost_usd: 0.00225,
  incomplete: false,
}

function row(name: string) {
  return within(screen.getByRole('group', { name: 'Usage' })).getByText(name)
    .nextElementSibling?.textContent
}

describe('UsageDisplay', () => {
  it('shows known session totals', () => {
    render(<UsageDisplay totals={KNOWN} lastCall={null} />)
    expect(row('Input tokens')).toBe('1,200')
    expect(row('Output tokens')).toBe('300')
    expect(row('Estimated cost')).toBe('$0.002250')
  })

  it('shows "unknown" instead of 0 when nothing is known', () => {
    render(
      <UsageDisplay
        totals={{
          input_tokens: 0,
          output_tokens: 0,
          cached_input_tokens: 0,
          estimated_cost_usd: 0,
          incomplete: true,
        }}
        lastCall={null}
      />,
    )
    expect(row('Input tokens')).toBe('unknown')
    expect(row('Output tokens')).toBe('unknown')
    expect(row('Estimated cost')).toBe('unknown')
  })

  it('marks totals that miss some calls as partial', () => {
    render(
      <UsageDisplay totals={{ ...KNOWN, incomplete: true }} lastCall={null} />,
    )
    expect(row('Input tokens')).toBe('1,200 (partial)')
    expect(row('Estimated cost')).toBe('$0.002250 (partial)')
    // REA-88: the `incomplete` flag is said in words too.
    expect(screen.getByText('Some usage unknown.')).toBeDefined()
  })

  it('says nothing is unknown when every call is known', () => {
    render(<UsageDisplay totals={KNOWN} lastCall={null} />)
    expect(screen.queryByText('Some usage unknown.')).toBeNull()
  })

  it('shows "unknown" for the unknown values of the last call', () => {
    const call: CallUsage = {
      llm_call_id: 'c1',
      input_tokens: 10,
      output_tokens: null,
      cached_input_tokens: null,
      reasoning_tokens: null,
      estimated_cost_usd: null,
      ttft_ms: null,
      latency_ms: 120,
    }
    render(<UsageDisplay totals={KNOWN} lastCall={call} />)
    expect(row('Last call')).toBe('input 10, output unknown, cost unknown')
  })
})
