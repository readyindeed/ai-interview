// Node and edge IDs (M04 D3).
//
// The frontend assigns IDs as max+1 over the IDs currently present. Gaps are
// not filled: with n1 and n3 present the next node is n4. Deleting the highest
// node frees its number again, because only present IDs count. IDs never
// change once assigned, so the AI and later tool calls can refer to them
// across saves and revisions.

const MAX_NUMBER = 9999 // `[1-9]\d{0,3}` allows 1 to 9999.

/** The next free ID, or `null` when it would leave the D3 pattern. */
export function nextId(
  prefix: 'n' | 'e',
  items: readonly { id: string }[],
): string | null {
  // `[0-9]`, not `\d`, to match the backend's ASCII-only pattern.
  const pattern = new RegExp(`^${prefix}([1-9][0-9]{0,3})$`)
  let max = 0
  for (const item of items) {
    const match = pattern.exec(item.id)
    if (match?.[1] !== undefined) max = Math.max(max, Number(match[1]))
  }
  return max >= MAX_NUMBER ? null : `${prefix}${String(max + 1)}`
}
