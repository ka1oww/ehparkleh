import { describe, it, expect } from 'vitest'
import { formatForecastTime, readForecast } from './forecast'
import type { CarparkForecast } from './types'

const NOW = Date.parse('2026-12-16T09:00:00.000Z')

describe('readForecast', () => {
  it('reads nothing when the API sends no forecast', () => {
    expect(readForecast(undefined, NOW)).toBeNull()
    expect(readForecast(null, NOW)).toBeNull()
  })

  it('refuses a malformed forecast rather than guessing', () => {
    const bad = [
      { lots_available: -1, at: '2026-12-16T10:00:00.000Z' },
      { lots_available: 12.5, at: '2026-12-16T10:00:00.000Z' },
      { lots_available: '12', at: '2026-12-16T10:00:00.000Z' },
      { lots_available: 12, at: 'later' },
      { lots_available: 12 },
      'about 12',
    ] as unknown as CarparkForecast[]
    for (const forecast of bad) expect(readForecast(forecast, NOW)).toBeNull()
  })

  it('refuses a forecast for a time already past', () => {
    expect(readForecast({ lots_available: 12, at: '2026-12-16T08:59:00.000Z' }, NOW)).toBeNull()
  })

  it('reads a well-formed forecast for a time ahead', () => {
    expect(readForecast({ lots_available: 192, at: '2026-12-16T09:40:00.000Z' }, NOW)).toEqual({
      lots: 192,
      at: Date.parse('2026-12-16T09:40:00.000Z'),
    })
  })
})

describe('formatForecastTime', () => {
  it('writes Singapore time the way the boards do', () => {
    expect(formatForecastTime(Date.parse('2026-12-16T09:40:00.000Z'))).toBe('5.40pm')
    expect(formatForecastTime(Date.parse('2026-12-16T00:05:00.000Z'))).toBe('8.05am')
  })
})
