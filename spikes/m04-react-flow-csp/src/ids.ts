// M04 D3: the frontend assigns IDs as max+1 over the IDs currently present.
export function nextId(prefix: 'n' | 'e', items: readonly { id: string }[]): string {
  const pattern = new RegExp(`^${prefix}([1-9]\d{0,3})$`)
  let max = 0
  for (const item of items) {
    const match = pattern.exec(item.id)
    if (match?.[1] !== undefined) max = Math.max(max, Number(match[1]))
  }
  return `${prefix}${String(max + 1)}`
}
