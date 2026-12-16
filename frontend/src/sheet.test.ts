import { describe, it, expect } from 'vitest'
import { sheetHeights } from './sheet'
import { DEFAULT_RADIUS, hiddenFilterCount } from './filterState'

describe('sheetHeights', () => {
  it('leaves the map above half the sheet and never covers the search pill', () => {
    const h = sheetHeights(844, 80)
    expect(h.peek).toBe(104)
    expect(h.half).toBe(388)
    expect(h.full).toBe(764)
  })

  it('stays usable on a very short screen', () => {
    const h = sheetHeights(300, 80)
    expect(h.half).toBeLessThanOrEqual(h.full)
    expect(h.peek).toBeLessThanOrEqual(h.half)
  })
})

describe('hiddenFilterCount', () => {
  const none = { category: null, freeSunPh: false, hasLots: false, hasEv: false, hasCarwash: false, radius: DEFAULT_RADIUS }

  it('counts only what the chip row does not show', () => {
    expect(hiddenFilterCount(none)).toBe(0)
    expect(hiddenFilterCount({ ...none, category: 'HDB', hasLots: true, hasEv: true })).toBe(0)
    expect(hiddenFilterCount({ ...none, category: 'Street' })).toBe(1)
    expect(hiddenFilterCount({ ...none, freeSunPh: true, hasCarwash: true, radius: 1000 })).toBe(3)
  })
})
