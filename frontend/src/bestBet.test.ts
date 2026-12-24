import { describe, it, expect } from 'vitest'
import { sortBestBet } from './bestBet'
import type { CarparkForecast, ParkingEntry } from './types'

function hdb(id: string, distance_m: number, lots_available: number | null): ParkingEntry {
  return {
    source: 'hdb',
    id,
    name: null,
    address: id,
    lat: 1.37,
    lon: 103.85,
    distance_m,
    lots_available,
    total_lots: 100,
    type: 'Multi-storey',
    category: 'HDB',
    rate: { known: false, summary: '', first_hour: null, subsequent_half_hour: null, weekday_raw: null, saturday_raw: null, sunday_ph_raw: null },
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
}

function osm(id: string, distance_m: number): ParkingEntry {
  return { source: 'osm', id, name: id, lat: 1.3, lon: 103.8, distance_m, fee: null, parking_type: null, capacity: null }
}

const NOW = Date.parse('2026-12-15T19:47:00+08:00')
const ARRIVE = '2026-12-15T21:00:00+08:00'

/** An HDB carpark with its size and, when given, a forecast. */
function sized(
  id: string,
  distance_m: number,
  lots: number | null,
  total: number | null,
  forecast?: number | CarparkForecast | null,
): ParkingEntry {
  return {
    ...(hdb(id, distance_m, lots) as Extract<ParkingEntry, { source: 'hdb' }>),
    total_lots: total,
    forecast: typeof forecast === 'number' ? { lots_available: forecast, at: ARRIVE } : forecast,
  }
}

const order = (entries: ParkingEntry[]) => sortBestBet(entries, NOW).map((e) => e.id)

describe('sortBestBet', () => {
  it('puts carparks with live lots before ones with no data, and full ones last', () => {
    expect(
      order([hdb('full', 10, 0), hdb('no-data', 20, null), hdb('has-lots', 900, 5)]),
    ).toEqual(['has-lots', 'no-data', 'full'])
  })

  it('orders each tier by distance', () => {
    expect(
      order([
        hdb('lots-far', 400, 3),
        hdb('none-far', 300, null),
        hdb('lots-near', 100, 50),
        hdb('none-near', 50, null),
        hdb('full-far', 60, 0),
        hdb('full-near', 30, 0),
      ]),
    ).toEqual(['lots-near', 'lots-far', 'none-near', 'none-far', 'full-near', 'full-far'])
  })

  it('treats map-only parking as no data, never as full', () => {
    expect(order([hdb('full', 10, 0), osm('osm-lot', 500), hdb('lots', 800, 1)])).toEqual([
      'lots',
      'osm-lot',
      'full',
    ])
  })

  it('keeps the order the backend sent for exact ties', () => {
    expect(order([hdb('b', 100, 7), hdb('a', 100, 9)])).toEqual(['b', 'a'])
  })
})

describe('sortBestBet, nearly full with plenty close by', () => {
  it('puts the Hougang evening the right way round', () => {
    expect(order([sized('HG51', 70, 24, 175, 7), sized('HG60', 78, 293, 330, 284)])).toEqual(['HG60', 'HG51'])
  })

  it('moves one down on its live count alone, with no forecast', () => {
    expect(order([sized('tight', 70, 5, 60), sized('roomy', 200, 20, 60)])).toEqual(['roomy', 'tight'])
    expect(order([sized('ok', 70, 6, 60), sized('roomy', 200, 20, 60)])).toEqual(['ok', 'roomy'])
  })

  it('counts 10 lots as nearly full only in a carpark of 100 lots or more', () => {
    const roomy = sized('roomy', 80, 90, 300)
    expect(order([sized('a', 70, 10, 100), roomy])).toEqual(['roomy', 'a'])
    expect(order([sized('a', 70, 11, 100), roomy])).toEqual(['a', 'roomy'])
    expect(order([sized('a', 70, 10, 99), roomy])).toEqual(['a', 'roomy'])
    expect(order([sized('a', 70, 10, null), roomy])).toEqual(['a', 'roomy'])
  })

  it('keeps the nearest first when nothing close by has plenty', () => {
    const tight = sized('tight', 70, 3, 60)
    expect(order([tight, sized('far', 221, 300, 400)])).toEqual(['tight', 'far'])
    expect(order([tight, sized('some', 80, 19, 60)])).toEqual(['tight', 'some'])
    // Plenty now, but it may not have plenty on arrival.
    expect(order([tight, sized('filling', 80, 60, 200, 15)])).toEqual(['tight', 'filling'])
    expect(order([tight, sized('close', 220, 300, 400)])).toEqual(['close', 'tight'])
  })

  it('moves it just below the nearest one with plenty, and no further', () => {
    expect(
      order([
        sized('tight-1', 50, 2, 60),
        sized('tight-2', 60, 4, 60),
        sized('some', 70, 12, 60),
        sized('plenty', 90, 50, 200),
        sized('next', 95, 8, 60),
        sized('plenty-2', 120, 80, 200),
      ]),
    ).toEqual(['some', 'plenty', 'tight-1', 'tight-2', 'next', 'plenty-2'])
  })

  it('ignores a missing, expired or malformed forecast and goes on the live count', () => {
    const roomy = sized('roomy', 80, 200, 300)
    const bad = [
      undefined,
      null,
      { lots_available: 2, at: '2026-12-15T19:47:00+08:00' },
      { lots_available: 2, at: 'soon' },
      { lots_available: -1, at: ARRIVE },
      { lots_available: 2.5, at: ARRIVE },
      { lots_available: '2', at: ARRIVE } as unknown as CarparkForecast,
    ]
    for (const forecast of bad) {
      expect(order([sized('near', 70, 40, 60, forecast), roomy])).toEqual(['near', 'roomy'])
      expect(order([sized('near', 70, 4, 60, forecast), roomy])).toEqual(['roomy', 'near'])
      // The one with plenty goes on its live count too.
      expect(order([sized('near', 70, 4, 60), sized('roomy', 80, 200, 300, forecast)])).toEqual(['roomy', 'near'])
    }
  })

  it('never lets a forecast lift a carpark that is nearly full now', () => {
    expect(order([sized('near', 70, 3, 60, 40), sized('roomy', 80, 200, 300)])).toEqual(['roomy', 'near'])
  })

  it('never moves no data or FULL above one with room, whatever the forecast says', () => {
    expect(
      order([
        sized('full', 10, 0, 200, 150),
        sized('no-data', 20, null, 200, 150),
        osm('map-only', 30),
        sized('tight', 70, 1, 200, 0),
        sized('plenty', 80, 200, 300),
      ]),
    ).toEqual(['plenty', 'tight', 'no-data', 'map-only', 'full'])
  })

  it('keeps the backend order for ties, moved or not', () => {
    expect(
      order([sized('b', 70, 2, 60), sized('a', 70, 3, 60), sized('z', 90, 50, 60), sized('y', 90, 60, 60)]),
    ).toEqual(['z', 'y', 'b', 'a'])
    expect(order([sized('tight', 70, 2, 60), sized('plenty', 70, 50, 60)])).toEqual(['plenty', 'tight'])
  })

  it('holds its rules on many made-up lists, whatever order they come in', () => {
    let seed = 1
    const rand = (n: number) => {
      seed = (seed * 48271) % 2147483647
      return seed % n
    }
    for (let round = 0; round < 500; round++) {
      // Distances are all different, so the order cannot lean on the input's.
      const list = Array.from({ length: 12 }, (_, i) =>
        sized(
          `c${i}`,
          rand(40) * 12 + i,
          [null, 0, rand(12), rand(30), rand(300)][rand(5)],
          [40, 100, 300, null][rand(4)],
          rand(2) ? rand(60) : undefined,
        ),
      )
      const before = JSON.stringify(list)
      const sorted = sortBestBet(list, NOW)
      expect(sortBestBet([...list].reverse(), NOW)).toEqual(sorted)
      expect(sortBestBet(sorted, NOW)).toEqual(sorted)
      expect(JSON.stringify(list)).toBe(before)

      const tier = sorted.map((e) => {
        const lots = e.source === 'hdb' ? e.lots_available : null
        return lots === null ? 1 : lots > 0 ? 0 : 2
      })
      expect(tier).toEqual([...tier].sort())
      // Without anything close by that has plenty, it is distance alone.
      const none = list.map((e) => (e.source === 'hdb' && (e.lots_available ?? 0) >= 20 ? { ...e, lots_available: 19 } : e))
      const room = sortBestBet(none, NOW).filter((e) => e.source === 'hdb' && (e.lots_available ?? 0) > 0)
      expect(room).toEqual([...room].sort((a, b) => a.distance_m - b.distance_m))
    }
  })
})
