// Price sorting for the merged carpark list.
//
// `first_hour` is a per-HOUR price while `subsequent_half_hour` is per
// HALF-HOUR, so they are only comparable once they share a unit. The list
// sorts by what the first hour costs: carparks that publish a first-hour rate
// use it directly; flat "$X / 30 min" carparks (most HDB/URA ones, which have
// no separate first-hour field) cost twice that per hour. Anything without a
// usable price returns Infinity so unknowns sink below every priced entry.
// A carpark with two weekday prices sorts by the one in force now.

import type { ParkingEntry, ResolvedRate } from './types'

export function priceValue(e: ParkingEntry): number {
  if (e.source !== 'hdb' || !e.rate.known) return Number.POSITIVE_INFINITY
  if (e.rate.now) return e.rate.now_first_hour ?? Number.POSITIVE_INFINITY
  if (e.rate.first_hour != null) return e.rate.first_hour
  const halfHour = e.rate.subsequent_half_hour
  if (halfHour != null) return halfHour * 2
  return Number.POSITIVE_INFINITY
}

// The one short price a list card carries: "$1.20/hr" for the flat half-hour
// rates (most HDB and URA carparks), "$1.07 first hr" where a first-hour price
// is published, and the price in force now ("$2.14 per entry") where there are
// two weekday prices. The full rate (weekday, Saturday, the daily cap) stays in the
// opened card, so the list line stays short enough never to be cut off.
// Returns null when there is no usable price; a known rate with no number in
// it falls back to its summary rather than saying nothing.
export function shortPrice(e: ParkingEntry): string | null {
  if (e.source !== 'hdb' || !e.rate.known) return null
  const money = (v: number) => `$${v.toFixed(2)}`
  const year = e.rate.as_of ? ` (${e.rate.as_of})` : ''
  if (e.rate.now) return `${e.rate.now}${year}`
  const { first_hour: firstHour, subsequent_half_hour: halfHour } = e.rate
  if (firstHour != null) return firstHour === 0 ? 'Free first hr' : `${money(firstHour)} first hr${year}`
  if (halfHour != null) return halfHour === 0 ? 'Free' : `${money(halfHour * 2)}/hr${year}`
  // The summary holds both weekday prices where there are two: too long here.
  return e.rate.weekday_raw || e.rate.summary || null
}

/** What every surface says in place of a price it does not have. */
export function noPriceText(rate: ResolvedRate): string {
  return rate.season_only ? 'Season parking only' : 'Rate unknown'
}
