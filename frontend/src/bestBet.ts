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
// A no-data carpark still shows, just below the ones we can vouch for. Ties
// keep the order the backend sent, because Array.prototype.sort is stable.

import type { ParkingEntry } from './types'

function bestBetTier(e: ParkingEntry): 0 | 1 | 2 {
  if (e.source !== 'hdb' || e.lots_available === null) return 1
  return e.lots_available > 0 ? 0 : 2
}

/** Comparator for `Array.prototype.sort`: best bet first. */
export function compareBestBet(a: ParkingEntry, b: ParkingEntry): number {
  return bestBetTier(a) - bestBetTier(b) || a.distance_m - b.distance_m
}
