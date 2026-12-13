import type { CallUsage, UsageTotals } from '../api/interview'
import {
  formatCost,
  formatKnown,
  formatTokens,
  formatTotal,
} from './usageFormat'

// D13: an unknown value is shown as "unknown", never as 0 (see usageFormat.ts).

interface Props {
  totals: UsageTotals
  /** The latest provider call of this page, from `usage_updated`. */
  lastCall: CallUsage | null
}

export default function UsageDisplay({ totals, lastCall }: Props) {
  return (
    <section className="usage" role="group" aria-label="Usage">
      <h2>Usage</h2>
      <dl>
        <dt>Input tokens</dt>
        <dd>
          {formatTotal(totals.input_tokens, totals.incomplete, formatTokens)}
        </dd>
        <dt>Output tokens</dt>
        <dd>
          {formatTotal(totals.output_tokens, totals.incomplete, formatTokens)}
        </dd>
        <dt>Estimated cost</dt>
        <dd>
          {formatTotal(
            totals.estimated_cost_usd,
            totals.incomplete,
            formatCost,
          )}
        </dd>
        {lastCall !== null && (
          <>
            <dt>Last call</dt>
            <dd>
              {`input ${formatKnown(lastCall.input_tokens, formatTokens)}, ` +
                `output ${formatKnown(lastCall.output_tokens, formatTokens)}, ` +
                `cost ${formatKnown(lastCall.estimated_cost_usd, formatCost)}`}
            </dd>
          </>
        )}
      </dl>
      {/* REA-88: the `incomplete` flag in words, not only as "(partial)". */}
      {totals.incomplete && <p className="usage-note">Some usage unknown.</p>}
    </section>
  )
}
