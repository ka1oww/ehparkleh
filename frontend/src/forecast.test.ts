import { describe, it, expect, vi } from 'vitest'
import {
  FORECAST_BATCH,
  fetchForecasts,
  formatForecastTime,
  readForecast,
  readForecastResponse,
} from './forecast'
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

describe('readForecastResponse', () => {
  const asked = new Set(['BE3', 'BE4'])

  it('keeps the median and time of each carpark asked about', () => {
    const body = {
      at: '2026-12-16T17:40:00+08:00',
      forecasts: [
        { carpark: 'BE3', lots_available: 358, p10: 340, p90: 370, at: '2026-12-16T17:40:00+08:00' },
        { carpark: 'ZZ9', lots_available: 5, p10: 1, p90: 9, at: '2026-12-16T17:40:00+08:00' },
      ],
    }
    expect(readForecastResponse(body, asked)).toEqual({
      BE3: { lots_available: 358, at: '2026-12-16T17:40:00+08:00' },
    })
  })

  it('reads nothing from a body that is not a forecast answer', () => {
    for (const body of [null, [], 'x', { forecasts: 'x' }, { forecasts: [null, { carpark: 'BE3' }] }]) {
      expect(readForecastResponse(body, asked)).toEqual({})
    }
  })
})

describe('fetchForecasts', () => {
  const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body })

  it('asks once per arrival time, in batches the backend accepts, and merges the answers', async () => {
    const urls: URL[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input))
        urls.push(url)
        const at = url.searchParams.get('arrive')
        return ok({
          forecasts: url.searchParams
            .getAll('carpark')
            .map((id) => ({ carpark: id, lots_available: 7, p10: 5, p90: 9, at })),
        })
      }),
    )
    const t1 = Date.parse('2026-12-16T09:40:00.000Z')
    const t2 = Date.parse('2026-12-16T09:45:00.000Z')
    const many = Array.from({ length: FORECAST_BATCH + 1 }, (_, i) => ({ id: `c${i}`, arrive: t1 }))
    const found = await fetchForecasts('https://api.test', [...many, { id: 'far', arrive: t2 }])

    expect(urls.map((u) => [u.pathname, u.searchParams.getAll('carpark').length, u.searchParams.get('arrive')])).toEqual([
      ['/api/forecast', FORECAST_BATCH, '2026-12-16T09:40:00.000Z'],
      ['/api/forecast', 1, '2026-12-16T09:40:00.000Z'],
      ['/api/forecast', 1, '2026-12-16T09:45:00.000Z'],
    ])
    expect(Object.keys(found)).toHaveLength(FORECAST_BATCH + 2)
    expect(found.far).toEqual({ lots_available: 7, at: '2026-12-16T09:45:00.000Z' })
    vi.unstubAllGlobals()
  })

  it('returns nothing, without throwing, when the backend fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })))
    expect(await fetchForecasts('https://api.test', [{ id: 'BE3', arrive: NOW + 3_600_000 }])).toEqual({})
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('Failed to fetch'))))
    expect(await fetchForecasts('https://api.test', [{ id: 'BE3', arrive: NOW + 3_600_000 }])).toEqual({})
    vi.unstubAllGlobals()
  })
})
