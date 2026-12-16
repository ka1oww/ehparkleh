import { describe, it, expect } from 'vitest'
import { estimateArrival, MAX_ARRIVAL_MIN, MIN_PER_KM, SETTING_OFF_MIN } from './arrival'

const NOW = Date.parse('2026-12-16T08:37:10.000Z') // 4.37pm in Singapore
const MIN = 60_000

describe('estimateArrival', () => {
  it('adds the setting-off time and the drive, then rounds up to 5 minutes', () => {
    // 160 m: 5 + 0.4 min from 4.37pm is 4.42pm, shown as 4.45pm.
    expect(estimateArrival(160, NOW)).toBe(Date.parse('2026-12-16T08:45:00.000Z'))
    // 10 km: 5 + 26 min, 5.08pm, shown as 5.10pm.
    expect(estimateArrival(10_000, NOW)).toBe(Date.parse('2026-12-16T09:10:00.000Z'))
  })

  it('is never sooner than the setting-off time', () => {
    const arrive = estimateArrival(0, NOW)!
    expect(arrive - NOW).toBeGreaterThanOrEqual(SETTING_OFF_MIN * MIN)
    expect(arrive % (5 * MIN)).toBe(0)
  })

  it('gives no arrival time for a trip too long to forecast, or a bad distance', () => {
    const tooFar = ((MAX_ARRIVAL_MIN - SETTING_OFF_MIN) / MIN_PER_KM + 1) * 1000
    expect(estimateArrival(tooFar, NOW)).toBeNull()
    expect(estimateArrival(Number.NaN, NOW)).toBeNull()
    expect(estimateArrival(-5, NOW)).toBeNull()
  })
})
