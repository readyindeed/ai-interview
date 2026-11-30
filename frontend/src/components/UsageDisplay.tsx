import type { CallUsage, UsageTotals } from '../api/interview'

// D13: an unknown value is shown as "unknown", never as 0. Session totals are
// sums of the known values; `incomplete` says some call had unknown usage, so
// a sum is marked "(partial)", and a sum of nothing known is "unknown".

const tokens = new Intl.NumberFormat('en-US')

function formatCost(usd: number): string {
  return `$${usd.toFixed(6)}`
}

function total(
  value: number,
  incomplete: boolean,
  format: (v: number) => string,
) {
  if (!incomplete) return format(value)
  if (value === 0) return 'unknown'
  return `${format(value)} (partial)`
}

function known(value: number | null, format: (v: number) => string): string {
  return value === null ? 'unknown' : format(value)
}

interface Props {
  totals: UsageTotals
  /** The latest provider call of this page, from `usage_updated`. */
  lastCall: CallUsage | null
}

export default function UsageDisplay({ totals, lastCall }: Props) {
  const formatTokens = (v: number) => tokens.format(v)
  return (
    <section className="usage" role="group" aria-label="Usage">
      <h2>Usage</h2>
      <dl>
        <dt>Input tokens</dt>
        <dd>{total(totals.input_tokens, totals.incomplete, formatTokens)}</dd>
        <dt>Output tokens</dt>
        <dd>{total(totals.output_tokens, totals.incomplete, formatTokens)}</dd>
        <dt>Estimated cost</dt>
        <dd>
          {total(totals.estimated_cost_usd, totals.incomplete, formatCost)}
        </dd>
        {lastCall !== null && (
          <>
            <dt>Last call</dt>
            <dd>
              {`input ${known(lastCall.input_tokens, formatTokens)}, ` +
                `output ${known(lastCall.output_tokens, formatTokens)}, ` +
                `cost ${known(lastCall.estimated_cost_usd, formatCost)}`}
            </dd>
          </>
        )}
      </dl>
    </section>
  )
}
