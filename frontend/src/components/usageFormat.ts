// How usage numbers read (M01 D13): an unknown value is "unknown", never 0.
// Shared by the chat's usage panel and the session history (REA-88).

const tokens = new Intl.NumberFormat('en-US')

export function formatTokens(value: number): string {
  return tokens.format(value)
}

export function formatCost(usd: number): string {
  return `$${usd.toFixed(6)}`
}

/**
 * A session total. Totals are sums of the known values; `incomplete` says some
 * call had unknown usage, so a sum is marked "(partial)", and a sum of nothing
 * known is "unknown".
 */
export function formatTotal(
  value: number,
  incomplete: boolean,
  format: (v: number) => string,
): string {
  if (!incomplete) return format(value)
  if (value === 0) return 'unknown'
  return `${format(value)} (partial)`
}

/** One call's value, which is `null` when the provider did not report it. */
export function formatKnown(
  value: number | null,
  format: (v: number) => string,
): string {
  return value === null ? 'unknown' : format(value)
}
