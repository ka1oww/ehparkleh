// "Best bet first": the phone's default order.
//
// Nearest-first put a mall with no live count above an estate carpark with
// hundreds of lots free. A driver who has to pick one wants the nearest place
// that is known to have room, so the list is sorted in three tiers, each by
// distance:
//
//   1. a live count with lots free,
//   2. no live count at all (it may have room; we cannot say),
//   3. a live count that reads FULL.
//
// A no-data carpark still shows, just below the ones we can vouch for.
//
// Inside the first tier one thing outranks distance. A carpark that is nearly
// full now, or that may be nearly full on arrival, moves down to just below the
// nearest carpark close by that has plenty of lots. With no such carpark it
// stays where its distance puts it. It never leaves its tier.
//
// Whether a carpark moves depends on the whole list, not on a pair, so it is
// settled first and turned into one sort key per carpark. Comparing keys is
// always consistent, and exact ties keep the order the backend sent, because
// Array.prototype.sort is stable.

import { readForecast } from './forecast'
import { OUTLOOK_FULL_LOTS, OUTLOOK_GOOD_LOTS } from './trip'
import type { ParkingEntry } from './types'

/**
 * The levels were picked from recorded evenings (docs/arrival-forecast.md).
 * Nearly full and plenty start from the trip warning's own numbers. A big
 * carpark's last lots go faster, so 10 left there carry much the same risk as
 * 5 in a small one.
 */
export const BIG_CARPARK_LOTS = 100
export const BIG_CARPARK_FULL_LOTS = 10
/** Close by: at most this much further from the searched place. */
export const CLOSE_BY_M = 150

function bestBetTier(e: ParkingEntry): 0 | 1 | 2 {
  if (e.source !== 'hdb' || e.lots_available === null) return 1
  return e.lots_available > 0 ? 0 : 2
}

function isNearlyFull(lots: number, total: number | null): boolean {
  return lots <= (total !== null && total >= BIG_CARPARK_LOTS ? BIG_CARPARK_FULL_LOTS : OUTLOOK_FULL_LOTS)
}

/**
 * The fewest lots to count on: the live count, or the forecast on arrival when
 * there is a usable one and it is lower. Null without a live count of lots free.
 */
function lotsToCountOn(e: ParkingEntry, now: number): number | null {
  if (e.source !== 'hdb' || e.lots_available === null || e.lots_available <= 0) return null
  const forecast = readForecast(e.forecast, now)
  return forecast ? Math.min(e.lots_available, forecast.lots) : e.lots_available
}

/** The entries in best-bet order. The input is left as it was. */
export function sortBestBet(entries: readonly ParkingEntry[], now: number = Date.now()): ParkingEntry[] {
  const lots = entries.map((e) => lotsToCountOn(e, now))
  const plenty = entries
    .filter((_, i) => (lots[i] ?? 0) >= OUTLOOK_GOOD_LOTS)
    .map((e) => e.distance_m)
    .sort((a, b) => a - b)

  const rows = entries.map((entry, i) => {
    const own = entry.distance_m
    const n = lots[i]
    const nearlyFull =
      n !== null && isNearlyFull(n, entry.source === 'hdb' ? entry.total_lots : null)
    const below = nearlyFull ? plenty.find((d) => d >= own && d <= own + CLOSE_BY_M) : undefined
    return { entry, tier: bestBetTier(entry), at: below ?? own, moved: below === undefined ? 0 : 1 }
  })
  return rows
    .sort(
      (a, b) =>
        a.tier - b.tier ||
        a.at - b.at ||
        a.moved - b.moved ||
        a.entry.distance_m - b.entry.distance_m,
    )
    .map((r) => r.entry)
}
