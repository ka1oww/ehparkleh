import { describe, it, expect } from 'vitest'
import { noPriceText, priceValue, shortPrice } from '@/pricing'
import type { Carpark, OsmParking, ParkingEntry, ResolvedRate } from '@/types'

// A priced HDB carpark: only `rate` varies across these tests.
function hdb(rate: Partial<ResolvedRate>): ParkingEntry {
  const base: Carpark = {
    id: 'T1',
    name: null,
    address: 'TEST CARPARK',
    lat: 1.3,
    lon: 103.8,
    distance_m: 100,
    lots_available: null,
    total_lots: null,
    type: null,
    category: null,
    rate: {
      known: false,
      summary: 'unknown',
      first_hour: null,
      subsequent_half_hour: null,
      weekday_raw: null,
      saturday_raw: null,
      sunday_ph_raw: null,
      ...rate,
    },
    free_parking_info: null,
    sources: ['hdb'],
    ev: false,
    ev_total: null,
    ev_available: null,
    ev_operators: [],
    ev_max_power_kw: null,
    carwash: false,
    carwash_operator: null,
  }
  return { ...base, source: 'hdb' }
}

function osm(): ParkingEntry {
  const base: OsmParking = {
    id: 'osm-1',
    name: 'OSM LOT',
    lat: 1.3,
    lon: 103.8,
    distance_m: 100,
    source: 'openstreetmap',
    fee: null,
    parking_type: null,
    capacity: null,
  }
  return { ...base, source: 'osm' }
}

describe('priceValue', () => {
  it('compares a flat $/30min carpark against a $/hour carpark in the same unit', () => {
    // Real shapes from the served dataset: most HDB carparks publish only
    // "$0.60 / 30 min" (subsequent_half_hour), while commercial ones publish
    // "$1.00 for 1st hr" (first_hour). $0.60 per half hour is $1.20 per hour,
    // so the commercial carpark is cheaper and must sort first.
    const hdbFlatHalfHour = hdb({ known: true, subsequent_half_hour: 0.6 })
    const hourlyFirstHour = hdb({ known: true, first_hour: 1.0 })

    expect([hdbFlatHalfHour, hourlyFirstHour].sort((a, b) => priceValue(a) - priceValue(b))).toEqual([
      hourlyFirstHour,
      hdbFlatHalfHour,
    ])
  })

  it('doubles a flat half-hour rate to its hourly equivalent', () => {
    // Albert-Centre-style central carpark: $1.20 / 30 min is really $2.40/hr.
    expect(priceValue(hdb({ known: true, subsequent_half_hour: 1.2 }))).toBe(2.4)
    expect(priceValue(hdb({ known: true, subsequent_half_hour: 0.6 }))).toBe(1.2)
  })

  it('uses first_hour as-is when published', () => {
    expect(
      priceValue(hdb({ known: true, first_hour: 2.2, subsequent_half_hour: 1.1 })),
    ).toBe(2.2)
  })

  it('sinks unknown-rate and OSM entries below every priced entry', () => {
    const priced = hdb({ known: true, subsequent_half_hour: 0.6 })
    const unpricedHdb = hdb({ known: true })
    const unknownHdb = hdb({})
    expect(priceValue(unpricedHdb)).toBe(Number.POSITIVE_INFINITY)
    expect(priceValue(unknownHdb)).toBe(Number.POSITIVE_INFINITY)
    expect(priceValue(osm())).toBe(Number.POSITIVE_INFINITY)

    const sorted = [unknownHdb, osm(), priced, unpricedHdb].sort(
      (a, b) => priceValue(a) - priceValue(b),
    )
    expect(sorted[0]).toBe(priced)
    // Stable sort: ties on Infinity keep their original relative order.
    expect(sorted.slice(1)).toEqual([unknownHdb, osm(), unpricedHdb])
  })
})

describe('shortPrice', () => {
  it('turns a flat half-hour rate into one hourly price', () => {
    // "$0.60 / 30 min (max $12/day)" on the list line is "$1.20/hr"; the cap
    // and the day-by-day rates wait in the opened card.
    expect(
      shortPrice(hdb({ known: true, summary: '$0.60 / 30 min (max $12/day)', subsequent_half_hour: 0.6 })),
    ).toBe('$1.20/hr')
  })

  it('says "first hr" when a first-hour price is published', () => {
    expect(
      shortPrice(
        hdb({
          known: true,
          summary: '$1.07 first hour, then $0.32 per 15 min (weekday)',
          first_hour: 1.07,
        }),
      ),
    ).toBe('$1.07 first hr')
  })

  it('says Free for a zero price instead of $0.00', () => {
    expect(shortPrice(hdb({ known: true, subsequent_half_hour: 0 }))).toBe('Free')
    expect(shortPrice(hdb({ known: true, first_hour: 0 }))).toBe('Free first hr')
  })

  it('gives the price in force now where there are two weekday prices', () => {
    const evening = { known: true, first_hour: 1.07, now: '$2.14 per entry', now_first_hour: 2.14 }
    expect(shortPrice(hdb(evening))).toBe('$2.14 per entry')
    expect(shortPrice(hdb({ ...evening, as_of: 2018 }))).toBe('$2.14 per entry (2018)')
    expect(priceValue(hdb(evening))).toBe(2.14)
  })

  it('keeps to the daytime price when neither is known to apply', () => {
    const weekend = { known: true, summary: '7am-6pm: $3 per hr; Aft 6pm: $1.20 per hr (weekday)', now: null }
    expect(shortPrice(hdb({ ...weekend, weekday_raw: '7am-6pm: $3 per hr' }))).toBe('7am-6pm: $3 per hr')
  })

  it('falls back to the summary when a known rate carries no number', () => {
    expect(shortPrice(hdb({ known: true, summary: 'Coupon parking' }))).toBe('Coupon parking')
  })

  it('has nothing to say for an unknown rate or an OSM pin', () => {
    expect(shortPrice(hdb({}))).toBeNull()
    expect(shortPrice(osm())).toBeNull()
  })
})

describe('a missing or old price', () => {
  it('names season parking, and otherwise says the rate is unknown', () => {
    const rateOf = (rate: Partial<ResolvedRate>) => (hdb(rate) as Carpark).rate
    expect(noPriceText(rateOf({ season_only: true }))).toBe('Season parking only')
    expect(noPriceText(rateOf({}))).toBe('Rate unknown')
  })

  it('puts the year on a short price known to be old', () => {
    expect(shortPrice(hdb({ known: true, first_hour: 1.3, subsequent_half_hour: 0.65, as_of: 2018 }))).toBe(
      '$1.30 first hr (2018)',
    )
  })

  it('reads Free for a carpark checked as free', () => {
    const free = hdb({ known: true, summary: 'Free parking', subsequent_half_hour: 0 })
    expect(shortPrice(free)).toBe('Free')
    expect(priceValue(free)).toBe(0)
  })
})
