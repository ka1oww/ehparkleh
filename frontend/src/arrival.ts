// When a driver would reach a carpark: version 1 of the arrival time.
//
// It is estimated once, from the distance, when a search's results arrive. No
// location tracking: the distance is from where the driver last asked to be
// located (Near me), or else from the searched place. Version 2 (a live arrival
// time from the driver's location during a trip) is a later step.

/** Minutes to get going and to find the entrance, on top of the drive itself. */
export const SETTING_OFF_MIN = 5
/**
 * Driving minutes per kilometre of straight-line distance. Roads run about 1.3
 * times the straight line, at about 30 km/h in town with its junctions:
 * 1.3 / 30 * 60 = 2.6.
 */
export const MIN_PER_KM = 2.6
/** Arrival times sit on this grid, the same 5 minutes the backend forecasts on. */
export const ARRIVAL_STEP_MIN = 5
/** Beyond this the forecast would be more than two hours out: show none. */
export const MAX_ARRIVAL_MIN = 100

const STEP_MS = ARRIVAL_STEP_MIN * 60_000

/**
 * The estimated arrival time (epoch ms), rounded up to the next 5 minutes, or
 * null when the distance is unusable or the trip too long to forecast.
 */
export function estimateArrival(distanceM: number, now: number = Date.now()): number | null {
  const minutes = tripMinutes(distanceM)
  if (minutes === null || minutes > MAX_ARRIVAL_MIN) return null
  return Math.ceil((now + minutes * 60_000) / STEP_MS) * STEP_MS
}

/**
 * The same estimate with no two-hour cap, for Trip mode: a long trip still
 * needs an arrival time to end itself by, even before it can be forecast.
 */
export function estimateTripArrival(distanceM: number, now: number = Date.now()): number | null {
  const minutes = tripMinutes(distanceM)
  if (minutes === null) return null
  return Math.ceil((now + minutes * 60_000) / STEP_MS) * STEP_MS
}

function tripMinutes(distanceM: number): number | null {
  if (!Number.isFinite(distanceM) || distanceM < 0) return null
  return SETTING_OFF_MIN + (distanceM / 1000) * MIN_PER_KM
}
