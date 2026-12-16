import { describe, it, expect } from 'vitest'
import { compareBestBet } from './bestBet'
import type { ParkingEntry } from './types'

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

const order = (entries: ParkingEntry[]) => [...entries].sort(compareBestBet).map((e) => e.id)

describe('compareBestBet', () => {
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
