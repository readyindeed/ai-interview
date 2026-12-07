import { describe, expect, it } from 'vitest'
import { nextId } from './ids'

// M04 D3: max+1 over the IDs currently present.
describe('nextId', () => {
  it('starts at 1 for an empty canvas', () => {
    expect(nextId('n', [])).toBe('n1')
    expect(nextId('e', [])).toBe('e1')
  })

  it('takes max+1 and does not fill gaps', () => {
    expect(nextId('n', [{ id: 'n1' }, { id: 'n3' }])).toBe('n4')
  })

  it('compares numbers, not strings (n10 is above n9)', () => {
    expect(nextId('n', [{ id: 'n9' }, { id: 'n10' }, { id: 'n2' }])).toBe('n11')
  })

  it('reuses the number of a deleted highest ID', () => {
    // n3 was deleted: only the IDs present count.
    expect(nextId('n', [{ id: 'n1' }, { id: 'n2' }])).toBe('n3')
  })

  it('ignores IDs of the other kind and IDs that do not match D3', () => {
    const items = [{ id: 'e7' }, { id: 'n05' }, { id: 'n0' }, { id: 'x9' }]
    expect(nextId('n', items)).toBe('n1')
    expect(nextId('e', items)).toBe('e8')
  })

  it('returns null when the next number would leave the D3 pattern', () => {
    expect(nextId('n', [{ id: 'n9999' }])).toBeNull()
    expect(nextId('e', [{ id: 'e9998' }])).toBe('e9999')
  })
})
