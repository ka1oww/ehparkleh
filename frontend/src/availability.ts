// Shared availability logic for the gantry-board lot counter.
//
// Turns raw (available, total) lot counts into a colour-coded state so the
// CarparkCard, the Leaflet map popup, and any other surface stay consistent.

export type AvailState = 'free' | 'some' | 'full' | 'nodata'

/** Count-only thresholds: this many lots free or more reads as plenty. */
export const COUNT_ONLY_PLENTY = 50
/** Count-only thresholds: this many lots free or fewer reads as almost full. */
export const COUNT_ONLY_FEW = 10

export interface Availability {
  state: AvailState
  /** Short status word, e.g. "Plenty", "Filling up". */
  label: string
  /** Lots free, or null when there's no live data. */
  available: number | null
  total: number | null
}

/**
 * Classify availability from live lot counts.
 *
 * Thresholds preserved from the original UI:
 *   > 40% free -> plenty, > 10% -> filling up, else almost full / no lots.
 *
 * Some live feeds report lots free with no total: the LTA DataMall counts for
 * the Orchard, Marina, HarbourFront and Jurong Lake District malls, and a URA
 * carpark whose count outgrows its listed size. A live count is still a live
 * count, so it is shown, classified by the number of lots free instead of a
 * fraction, and `total` stays null.
 */
export function getAvailability(
  available: number | null,
  total: number | null,
): Availability {
  if (available === null || total === 0) {
    return { state: 'nodata', label: 'No live data', available: null, total: null }
  }
  if (total === null) {
    if (available >= COUNT_ONLY_PLENTY) return { state: 'free', label: 'Plenty', available, total: null }
    if (available > COUNT_ONLY_FEW) return { state: 'some', label: 'Filling up', available, total: null }
    if (available > 0) return { state: 'full', label: 'Almost full', available, total: null }
    return { state: 'full', label: 'No lots', available, total: null }
  }
  const pct = available / total
  if (pct > 0.4) return { state: 'free', label: 'Plenty', available, total }
  if (pct > 0.1) return { state: 'some', label: 'Filling up', available, total }
  if (available > 0) return { state: 'full', label: 'Almost full', available, total }
  return { state: 'full', label: 'No lots', available, total }
}

/** Screen-reader wording for a live count, with its total when there is one. */
export function lotsAvailableText(a: Availability): string {
  return a.total === null
    ? `${a.available} lots available`
    : `${a.available} of ${a.total} lots available`
}

/** Hex colour for the map marker matching the availability state. */
export function availColor(state: AvailState): string {
  switch (state) {
    case 'free':
      return '#1C6E4A'
    case 'some':
      return '#E8A020'
    case 'full':
      return '#C8342A'
    default:
      return '#98917F'
  }
}
