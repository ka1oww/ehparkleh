import { describe, it, expect } from 'vitest'
import { getAvailability, availColor, type AvailState } from '@/availability'

describe('getAvailability', () => {
  it('returns nodata when the count is missing or total is zero', () => {
    expect(getAvailability(null, 100).state).toBe('nodata')
    expect(getAvailability(null, null).state).toBe('nodata')
    expect(getAvailability(0, 0).state).toBe('nodata')
  })

  it('shows a live count that has no total, classified by lots free', () => {
    // DataMall mall counts carry no total: they must not read as "No live data".
    expect(getAvailability(120, null)).toMatchObject({
      state: 'free',
      label: 'Plenty',
      available: 120,
      total: null,
    })
    expect(getAvailability(50, null)).toMatchObject({ state: 'free', label: 'Plenty' })
    expect(getAvailability(49, null)).toMatchObject({ state: 'some', label: 'Filling up' })
    expect(getAvailability(11, null)).toMatchObject({ state: 'some', label: 'Filling up' })
    expect(getAvailability(10, null)).toMatchObject({ state: 'full', label: 'Almost full' })
    expect(getAvailability(1, null)).toMatchObject({ state: 'full', label: 'Almost full' })
    expect(getAvailability(0, null)).toMatchObject({ state: 'full', label: 'No lots' })
  })

  it('classifies by fraction of lots free', () => {
    expect(getAvailability(50, 100)).toMatchObject({ state: 'free', label: 'Plenty' })
    expect(getAvailability(20, 100)).toMatchObject({ state: 'some', label: 'Filling up' })
    expect(getAvailability(5, 100)).toMatchObject({ state: 'full', label: 'Almost full' })
    expect(getAvailability(0, 100)).toMatchObject({ state: 'full', label: 'No lots' })
  })

  it('treats exactly 40% as "filling up" (threshold is strictly > 0.4)', () => {
    expect(getAvailability(40, 100).state).toBe('some')
  })
})

describe('availColor', () => {
  it('maps every state to a distinct hex colour', () => {
    const states: AvailState[] = ['free', 'some', 'full', 'nodata']
    const colours = states.map(availColor)
    expect(new Set(colours).size).toBe(states.length)
    expect(availColor('free')).toBe('#1C6E4A')
  })
})
