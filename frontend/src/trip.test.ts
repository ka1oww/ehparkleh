import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  alternativeCandidates,
  applyCheck,
  applyPushRecord,
  checkTrip,
  directionsHref,
  dismissWarning,
  isTripOver,
  loadTrip,
  outlookFor,
  parseTrip,
  pickAlternative,
  saveTrip,
  startTrip,
  switchTrip,
  TRIP_KEY,
  tripEndsAt,
  tripOutlook,
  type Trip,
  type TripAlternative,
  type TripCheck,
} from './trip'
import type { Carpark } from './types'

const MIN = 60_000
// 5.00pm Singapore time, on the 5-minute grid.
const NOW = Date.parse('2026-12-16T09:00:00.000Z')

const place = { id: 'BE3', title: 'Blk 187 Bishan St 13', lat: 1.35, lon: 103.85 }

const carpark = (id: string, distance_m: number, lots_available: number | null, total_lots: number | null = 200): Carpark => ({
  id,
  name: null,
  address: `Blk ${id}`,
  lat: 1.35,
  lon: 103.85,
  distance_m,
  lots_available,
  total_lots,
  type: 'Multi-storey',
  category: 'HDB',
  rate: { known: false, summary: '', first_hour: null, subsequent_half_hour: null, weekday_raw: null, saturday_raw: null, sunday_ph_raw: null },
  free_parking_info: null,
  sources: [],
  ev: false,
  ev_total: null,
  ev_available: null,
  ev_operators: [],
  ev_max_power_kw: null,
  carwash: false,
  carwash_operator: null,
})

// 1 km away: 5 + 2.6 = 7.6 minutes, rounded up to 10.
const trip = (over: Partial<Trip> = {}): Trip => ({
  ...(startTrip({ carpark: place, nav: 'gmaps', distanceM: 1000 }, NOW) as Trip),
  ...over,
})

const alt: TripAlternative = { id: 'BE4', title: 'Blk BE4', lat: 1.351, lon: 103.851, lots: 120, total: 300, distanceM: 220 }

const check = (forecastLots: number | null, alternative: TripAlternative | null = null): TripCheck => ({
  reading: {
    lots: 40,
    total: 200,
    checkedAt: NOW + MIN,
    forecast: forecastLots === null ? null : { lots: forecastLots, at: NOW + 10 * MIN },
  },
  alternative,
})

describe('startTrip', () => {
  it('estimates the arrival once, from the distance, on the 5-minute grid', () => {
    const t = trip()
    expect(t.arrive).toBe(NOW + 10 * MIN)
    expect(t.startedAt).toBe(NOW)
    expect(t.warned).toBe(false)
    expect(t.warning).toBeNull()
  })

  it('still starts a trip too long to forecast yet, so it can end itself', () => {
    const t = startTrip({ carpark: place, nav: 'waze', distanceM: 45_000 }, NOW)
    expect(t).not.toBeNull()
    expect(t!.arrive).toBeGreaterThan(NOW + 100 * MIN)
  })

  it('refuses a distance that gives no arrival time', () => {
    expect(startTrip({ carpark: place, nav: 'gmaps', distanceM: Number.NaN }, NOW)).toBeNull()
  })
})

describe('the end of a trip', () => {
  it('comes 15 minutes after the expected arrival', () => {
    const t = trip()
    expect(tripEndsAt(t)).toBe(NOW + 25 * MIN)
    expect(isTripOver(t, NOW + 25 * MIN - 1)).toBe(false)
    expect(isTripOver(t, NOW + 25 * MIN)).toBe(true)
  })
})

describe('outlook', () => {
  it('is green from 20 lots, amber from 6 to 19, red at 5 or fewer', () => {
    expect(outlookFor(200)).toBe('good')
    expect(outlookFor(20)).toBe('good')
    expect(outlookFor(19)).toBe('filling')
    expect(outlookFor(6)).toBe('filling')
    expect(outlookFor(5)).toBe('full')
    expect(outlookFor(0)).toBe('full')
  })

  it('is absent with no forecast, or once the arrival time has passed', () => {
    expect(tripOutlook(trip(), NOW)).toBeNull()
    const t = applyCheck(trip(), check(3))
    expect(tripOutlook(t, NOW + 5 * MIN)).toBe('full')
    expect(tripOutlook(t, NOW + 10 * MIN)).toBeNull()
  })
})

describe('the one warning', () => {
  it('is raised when the forecast says nearly full and there is somewhere else', () => {
    const t = applyCheck(trip(), check(3, alt))
    expect(t.warning).toEqual(alt)
    expect(t.warned).toBe(true)
  })

  it('is never raised without a forecast, however low the live count', () => {
    const lowNoForecast: TripCheck = { ...check(null, alt), reading: { ...check(null).reading, lots: 1 } }
    expect(applyCheck(trip(), lowNoForecast).warning).toBeNull()
    expect(applyCheck(trip(), lowNoForecast).warned).toBe(false)
  })

  it('is not raised for an amber outlook', () => {
    const t = applyCheck(trip(), check(8, alt))
    expect(t.warning).toBeNull()
    expect(t.crowded).toBe(false)
    expect(t.warned).toBe(false)
  })

  it('is a heads-up when nearly full with nowhere better to offer, once', () => {
    let t = applyCheck(trip(), check(2, null))
    expect(t.warning).toBeNull()
    expect(t.crowded).toBe(true)
    expect(t.warned).toBe(true)
    // It is the trip's one warning: an alternative turning up later is not offered.
    t = applyCheck(t, check(2, alt))
    expect(t.warning).toBeNull()
    // It is taken down if the forecast recovers, and put away by Keep going.
    expect(applyCheck(t, check(25)).crowded).toBe(false)
    expect(dismissWarning(t).crowded).toBe(false)
  })

  it('comes once per trip: after it is put away, later checks raise no other', () => {
    let t = applyCheck(trip(), check(3, alt))
    t = dismissWarning(t)
    expect(t.warning).toBeNull()
    t = applyCheck(t, check(2, { ...alt, id: 'BE9' }))
    expect(t.warning).toBeNull()
    expect(t.warned).toBe(true)
  })

  it('keeps the offered count current, and withdraws an offer that has filled up', () => {
    let t = applyCheck(trip(), check(3, alt))
    t = applyCheck(t, { ...check(2), nearby: { BE4: 133 } })
    expect(t.warning?.lots).toBe(133)
    t = applyCheck(t, { ...check(2), nearby: { BE4: 9 } })
    expect(t.warning).toBeNull()
    expect(t.warned).toBe(true)
  })

  it('is taken down if the forecast recovers, and does not come back', () => {
    let t = applyCheck(trip(), check(3, alt))
    t = applyCheck(t, check(25))
    expect(t.warning).toBeNull()
    t = applyCheck(t, check(2, alt))
    expect(t.warning).toBeNull()
  })
})

describe('applyPushRecord', () => {
  const record = (over: Partial<Parameters<typeof applyPushRecord>[1]> = {}) => ({
    trip: '',
    kind: 'switch' as const,
    to: alt,
    nav: 'gmaps' as const,
    tapped: false,
    ...over,
  })

  it('takes a tapped switch, once', () => {
    const t = trip()
    const switched = applyPushRecord(t, record({ trip: t.id, tapped: true }), NOW + MIN)
    expect(switched.carpark.id).toBe('BE4')
    expect(switched.warned).toBe(true)
    expect(applyPushRecord(switched, record({ trip: t.id, tapped: true }), NOW + 2 * MIN)).toBe(switched)
  })

  it('shows an untapped offer on the panel, or nothing after Keep going', () => {
    const t = trip()
    const shown = applyPushRecord(t, record({ trip: t.id }), NOW)
    expect(shown.warning).toEqual(alt)
    expect(shown.warned).toBe(true)
    const kept = applyPushRecord(t, record({ trip: t.id, kept: true }), NOW)
    expect(kept.warning).toBeNull()
    expect(kept.warned).toBe(true)
  })

  it('turns a heads-up notification into the panel heads-up', () => {
    const t = trip()
    const c = applyPushRecord(t, record({ trip: t.id, kind: 'crowded', to: null }), NOW)
    expect(c.crowded).toBe(true)
    expect(c.warned).toBe(true)
  })

  it('ignores a record for another trip, and one for a trip that already warned', () => {
    const t = trip()
    expect(applyPushRecord(t, record({ trip: 'someone-else' }), NOW)).toBe(t)
    const warned = { ...t, warned: true }
    expect(applyPushRecord(warned, record({ trip: t.id }), NOW)).toBe(warned)
  })
})

describe('switchTrip', () => {
  it('moves the trip to the offered carpark and keeps the arrival time', () => {
    const t = switchTrip(applyCheck(trip(), check(3, alt)), alt, NOW + MIN)
    expect(t.carpark).toEqual({ id: 'BE4', title: 'Blk BE4', lat: 1.351, lon: 103.851 })
    expect(t.arrive).toBe(NOW + 10 * MIN)
    expect(t.reading?.lots).toBe(120)
    expect(t.reading?.forecast).toBeNull()
    expect(t.warning).toBeNull()
    expect(t.warned).toBe(true)
  })

  it('pushes the arrival back when the hop over would take longer than that', () => {
    const t = switchTrip(trip(), alt, NOW + 9 * MIN)
    // 5 + 0.22 * 2.6 minutes from 5.09pm, rounded up: 5.15pm.
    expect(t.arrive).toBe(NOW + 15 * MIN)
  })

  it('opens directions in the app the trip started with', () => {
    expect(directionsHref(alt, 'gmaps')).toBe('https://www.google.com/maps/dir/?api=1&destination=1.351,103.851')
    expect(directionsHref(alt, 'waze')).toBe('https://www.waze.com/ul?ll=1.351,103.851&navigate=yes')
  })
})

describe('choosing the alternative', () => {
  it('keeps nearby carparks with plenty of live lots, nearest first, never the trip carpark', () => {
    const list = [
      carpark('BE3', 0, 200),
      carpark('FAR', 400, 300),
      carpark('LOW', 50, 12),
      carpark('NONE', 30, null),
      carpark('NEAR', 150, 80),
    ]
    expect(alternativeCandidates('BE3', list).map((c) => c.id)).toEqual(['NEAR', 'FAR'])
  })

  it('skips a candidate forecast to fall below plenty, and trusts one with no forecast', () => {
    const list = [carpark('NEAR', 150, 80), carpark('MALL', 300, 90, null)]
    const forecasts = { NEAR: { lots_available: 4, at: '2026-12-16T09:10:00.000Z' } }
    const picked = pickAlternative(list, forecasts, NOW)
    expect(picked).toEqual({ id: 'MALL', title: 'Blk MALL', lat: 1.35, lon: 103.85, lots: 90, total: null, distanceM: 300 })
    expect(pickAlternative([carpark('NEAR', 150, 80)], forecasts, NOW)).toBeNull()
  })
})

describe('checkTrip', () => {
  const okJson = (data: unknown) => ({ ok: true, status: 200, json: async () => data })
  const forecastAnswer = (lots: Record<string, number>) => (url: URL) => {
    const at = url.searchParams.get('arrive') ?? ''
    return okJson({
      forecasts: url.searchParams
        .getAll('carpark')
        .filter((id) => id in lots)
        .map((id) => ({ carpark: id, lots_available: lots[id], at })),
    })
  }
  const backend = (nearby: Carpark[] | null, forecast: (url: URL) => unknown) => {
    const calls: URL[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input))
        calls.push(url)
        if (url.pathname === '/api/carparks') {
          return nearby === null ? { ok: false, status: 503, json: async () => ({}) } : okJson(nearby)
        }
        return forecast(url)
      }),
    )
    return calls
  }

  afterEach(() => vi.unstubAllGlobals())

  it('reads the live count around the carpark and the forecast for the arrival', async () => {
    const calls = backend([carpark('BE3', 0, 140, 300)], forecastAnswer({ BE3: 120 }))
    const result = await checkTrip('https://api.test', trip(), NOW + MIN)
    expect(result).toEqual({
      reading: { lots: 140, total: 300, checkedAt: NOW + MIN, forecast: { lots: 120, at: NOW + 10 * MIN } },
      alternative: null,
      nearby: { BE3: 140 },
    })
    expect(calls[0].searchParams.get('radius')).toBe('500')
    expect(calls[1].searchParams.getAll('carpark')).toEqual(['BE3'])
    expect(Date.parse(calls[1].searchParams.get('arrive') ?? '')).toBe(NOW + 10 * MIN)
    // Plenty: no alternatives asked about.
    expect(calls).toHaveLength(2)
  })

  it('finds an alternative when the forecast says nearly full', async () => {
    const calls = backend(
      [carpark('BE3', 0, 9), carpark('BE4', 220, 120), carpark('BE5', 400, 300)],
      forecastAnswer({ BE3: 2, BE4: 100 }),
    )
    const result = await checkTrip('https://api.test', trip(), NOW + MIN)
    expect(result?.reading.forecast?.lots).toBe(2)
    expect(result?.alternative?.id).toBe('BE4')
    expect(calls[2].searchParams.getAll('carpark')).toEqual(['BE4', 'BE5'])
  })

  it('looks for no alternative once the trip has warned', async () => {
    const calls = backend([carpark('BE3', 0, 9), carpark('BE4', 220, 120)], forecastAnswer({ BE3: 2 }))
    const result = await checkTrip('https://api.test', trip({ warned: true }), NOW + MIN)
    expect(result?.alternative).toBeNull()
    expect(calls).toHaveLength(2)
  })

  it('with no forecast for the carpark, keeps the live count and offers nothing', async () => {
    const calls = backend([carpark('BE3', 0, 1), carpark('BE4', 220, 120)], forecastAnswer({}))
    const result = await checkTrip('https://api.test', trip(), NOW + MIN)
    expect(result).toEqual({
      reading: { lots: 1, total: 200, checkedAt: NOW + MIN, forecast: null },
      alternative: null,
      nearby: { BE3: 1, BE4: 120 },
    })
    expect(calls).toHaveLength(2)
  })

  it('asks for no forecast for a carpark with no live count, or an arrival too far ahead', async () => {
    let calls = backend([carpark('BE3', 0, null)], forecastAnswer({ BE3: 50 }))
    expect((await checkTrip('https://api.test', trip(), NOW + MIN))?.reading.lots).toBeNull()
    expect(calls).toHaveLength(1)

    calls = backend([carpark('BE3', 0, 50)], forecastAnswer({ BE3: 50 }))
    const long = startTrip({ carpark: place, nav: 'gmaps', distanceM: 45_000 }, NOW) as Trip
    expect((await checkTrip('https://api.test', long, NOW + MIN))?.reading.forecast).toBeNull()
    expect(calls).toHaveLength(1)
  })

  it('answers null when the live counts cannot be read, so the panel keeps what it had', async () => {
    backend(null, forecastAnswer({}))
    expect(await checkTrip('https://api.test', trip(), NOW + MIN)).toBeNull()
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('Failed to fetch'))))
    expect(await checkTrip('https://api.test', trip(), NOW + MIN)).toBeNull()
  })
})

describe('storage', () => {
  beforeEach(() => localStorage.clear())

  it('keeps a trip across a reload', () => {
    const t = applyCheck(trip({ nav: 'waze' }), check(3, alt))
    saveTrip(t)
    expect(loadTrip(NOW + 2 * MIN)).toEqual(t)
  })

  it('clears a trip that ended while the app was closed', () => {
    saveTrip(trip())
    expect(loadTrip(NOW + 25 * MIN)).toBeNull()
    expect(localStorage.getItem(TRIP_KEY)).toBeNull()
  })

  it('ignores a malformed or older record', () => {
    expect(parseTrip('not json')).toBeNull()
    // A trip stored before web push gets an id the server accepts.
    const legacy = parseTrip(JSON.stringify({ v: 1, carpark: place, startedAt: NOW, arrive: NOW }))
    expect(legacy?.id).toMatch(/^[A-Za-z0-9_-]{8,64}$/)
    expect(legacy?.crowded).toBe(false)
    expect(parseTrip(JSON.stringify({ v: 0, carpark: place, startedAt: NOW, arrive: NOW }))).toBeNull()
    expect(parseTrip(JSON.stringify({ v: 1, carpark: { id: 'x' }, startedAt: NOW, arrive: NOW }))).toBeNull()
    expect(parseTrip(JSON.stringify({ v: 1, carpark: place, startedAt: 'now', arrive: NOW }))).toBeNull()
  })

  it('clears the record when the trip ends', () => {
    saveTrip(trip())
    saveTrip(null)
    expect(localStorage.getItem(TRIP_KEY)).toBeNull()
  })
})
