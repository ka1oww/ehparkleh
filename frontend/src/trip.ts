// Trip mode, version 1: the app follows one trip to one carpark.
//
// Go starts a trip and still opens Google Maps or Waze for the directions. The
// arrival time is estimated once, at Go, from the distance, exactly as the
// card's forecast line does it (arrival.ts). There is no location tracking:
// a live arrival time from the driver's position is version 2.
//
// While the app is open the trip is checked about once a minute: the live
// count, the forecast for the arrival time, and the outlook it gives (good,
// filling, nearly full). If the carpark is forecast to be nearly full, the
// trip offers one nearby carpark with live lots, once per trip at most. With
// no such carpark it gives one heads-up that carparks nearby are filling up
// too. The trip ends itself 15 minutes after the expected arrival, or on End.
//
// Where the phone allows notifications, the server watches the trip with the
// same rule while the app is closed (push.ts, backend/trip_watch.py). The one
// warning is shared: whichever shows it first, the other stays quiet.
//
// Everything here is plain data and pure functions, so the lifecycle can be
// tested without a browser; useTrip.ts owns the timers and the storage.

import { estimateTripArrival, MAX_ARRIVAL_MIN } from './arrival'
import { fetchForecasts, readForecast, type ForecastReading } from './forecast'
import { gmapsHref, wazeHref } from './navLinks'
import type { PushRecord } from './push'
import type { Carpark, CarparkForecast } from './types'

/** Where the trip is kept, so it survives a trip out to Maps and a reload. */
export const TRIP_KEY = 'ehparkleh:trip'
const VERSION = 1

/** How often an open app checks the trip. */
export const TRIP_REFRESH_MS = 60_000
/** A trip ends itself this long after the expected arrival. */
export const TRIP_GRACE_MS = 15 * 60_000
/** A live count read this recently is tagged LIVE; older reads RECENT. */
export const TRIP_LIVE_MS = 3 * 60_000

/**
 * The outlook thresholds, on the forecast's median lots at arrival. The
 * model's typical error is about 4 to 5 lots at 30 to 60 minutes ahead
 * (docs/arrival-forecast.md), so:
 *
 *   20 or more   good     (green): several times the error, a lot is very likely
 *   6 to 19      filling  (amber): probably fine, but it could be tight
 *   5 or fewer   full     (red):   nearly full, within the error of none left
 */
export const OUTLOOK_GOOD_LOTS = 20
export const OUTLOOK_FULL_LOTS = 5

/** Alternatives are looked for within this distance of the trip's carpark. */
export const ALTERNATIVE_RADIUS_M = 500
/** At most this many nearby carparks are asked about for the one offer. */
export const ALTERNATIVE_CANDIDATES = 8

export type NavApp = 'gmaps' | 'waze'
export type Outlook = 'good' | 'filling' | 'full'

/** A carpark as a trip remembers it. */
export interface TripPlace {
  id: string
  title: string
  lat: number
  lon: number
}

/** What the last check of the trip's carpark found. */
export interface TripReading {
  /** Live lots free, or null when the carpark has no live count. */
  lots: number | null
  total: number | null
  checkedAt: number
  /** The forecast for the arrival time, when there is one. */
  forecast: ForecastReading | null
}

/** The one nearby carpark a nearly-full trip offers instead. */
export interface TripAlternative extends TripPlace {
  lots: number
  total: number | null
  /** Metres from the trip's carpark. */
  distanceM: number
}

export interface Trip {
  v: typeof VERSION
  /** A random id the server knows the trip by, for web push. */
  id: string
  carpark: TripPlace
  nav: NavApp
  startedAt: number
  /** Expected arrival, epoch ms, on the 5-minute grid. */
  arrive: number
  reading: TripReading | null
  /** True once the trip has warned, here or by notification: one warning per trip. */
  warned: boolean
  /** The offer on screen, until it is taken, dismissed or no longer true. */
  warning: TripAlternative | null
  /**
   * The heads-up on screen: nearly full and nothing better nearby. Shown until
   * dismissed or the forecast recovers.
   */
  crowded: boolean
}

/** A random trip id, in the form the server accepts. */
export function newTripId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  } catch {
    /* fall through */
  }
  return `t${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`
}

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

export interface TripStart {
  carpark: TripPlace
  nav: NavApp
  /** Metres from the driver (or the searched place) to the carpark. */
  distanceM: number
  /** What the card already knew, so the panel has a number at once. */
  reading?: TripReading | null
}

/** A new trip, or null when the distance cannot give an arrival time. */
export function startTrip(start: TripStart, now: number): Trip | null {
  const arrive = estimateTripArrival(start.distanceM, now)
  if (arrive === null) return null
  return {
    v: VERSION,
    id: newTripId(),
    carpark: { ...start.carpark },
    nav: start.nav,
    startedAt: now,
    arrive,
    reading: start.reading ?? null,
    warned: false,
    warning: null,
    crowded: false,
  }
}

/** When the trip ends itself. */
export function tripEndsAt(trip: Trip): number {
  return trip.arrive + TRIP_GRACE_MS
}

export function isTripOver(trip: Trip, now: number): boolean {
  return now >= tripEndsAt(trip)
}

/** The outlook for a forecast number of free lots. */
export function outlookFor(lots: number): Outlook {
  if (lots >= OUTLOOK_GOOD_LOTS) return 'good'
  if (lots > OUTLOOK_FULL_LOTS) return 'filling'
  return 'full'
}

/** The trip's forecast, while it is still ahead of us. */
export function tripForecast(trip: Trip, now: number): ForecastReading | null {
  const f = trip.reading?.forecast
  if (!f || f.at <= now) return null
  return f
}

/** The outlook the panel shows, or null with no forecast to go on. */
export function tripOutlook(trip: Trip, now: number): Outlook | null {
  const f = tripForecast(trip, now)
  return f ? outlookFor(f.lots) : null
}

/** Whether the arrival is inside the window the backend forecasts. */
export function canForecast(trip: Trip, now: number): boolean {
  return trip.arrive > now && trip.arrive - now <= MAX_ARRIVAL_MIN * 60_000
}

/** Whether the panel's live count may be tagged LIVE. */
export function readingIsLive(reading: TripReading | null, now: number): boolean {
  return reading !== null && now - reading.checkedAt <= TRIP_LIVE_MS
}

/** What one check found. */
export interface TripCheck {
  reading: TripReading
  /** A carpark to offer, found only when the trip is forecast nearly full. */
  alternative: TripAlternative | null
  /** Live lots of the carparks around the trip's, so an offer on screen stays current. */
  nearby?: Record<string, number | null>
}

/**
 * The trip after a check. A nearly-full forecast raises the one warning the
 * trip is allowed: the alternative, or with none the heads-up that carparks
 * nearby are filling up too. A warning still on screen is taken down if the
 * forecast no longer says nearly full.
 */
export function applyCheck(trip: Trip, check: TripCheck): Trip {
  const next: Trip = { ...trip, reading: check.reading }
  const full = check.reading.forecast !== null && outlookFor(check.reading.forecast.lots) === 'full'
  if (!trip.warned && full) {
    // checkTrip looked for an alternative, as it does for every unwarned
    // nearly-full trip, so none here means there is nothing better nearby.
    next.warned = true
    if (check.alternative) next.warning = check.alternative
    else next.crowded = true
  } else if ((trip.warning || trip.crowded) && !full) {
    next.warning = null
    next.crowded = false
  } else if (trip.warning) {
    // The offer says "has N lots now", so N moves with the live count. One
    // that has dropped below plenty is no longer worth offering.
    const lots = check.nearby?.[trip.warning.id]
    if (typeof lots === 'number') {
      next.warning = lots >= OUTLOOK_GOOD_LOTS ? { ...trip.warning, lots } : null
    }
  }
  return next
}

/** Put the warning away. The trip has had its one warning either way. */
export function dismissWarning(trip: Trip): Trip {
  return { ...trip, warning: null, crowded: false, warned: true }
}

/**
 * The trip after the server's notification for it: the warning counts as
 * shown, and a tapped switch is taken. Untapped, the switch offer is put on
 * the panel as if the app had found it (unless the driver chose Keep going),
 * so the app and the banner tell the same story.
 */
export function applyPushRecord(trip: Trip, record: PushRecord, now: number): Trip {
  if (record.trip !== trip.id) return trip
  if (record.kind === 'switch' && record.to) {
    if (record.tapped) {
      return trip.carpark.id === record.to.id ? trip : switchTrip(trip, record.to, now)
    }
    if (trip.warned) return trip
    return { ...trip, warned: true, warning: record.kept ? null : record.to }
  }
  if (trip.warned) return trip
  return { ...trip, warned: true, crowded: !record.kept }
}

/**
 * Switch the trip to the offered carpark. It is nearby, so the arrival time
 * stays as it was unless the hop from the old carpark would take longer than
 * that from now.
 */
export function switchTrip(trip: Trip, to: TripAlternative, now: number): Trip {
  const hop = estimateTripArrival(to.distanceM, now)
  const arrive = hop === null ? trip.arrive : Math.max(trip.arrive, hop)
  return {
    ...trip,
    carpark: { id: to.id, title: to.title, lat: to.lat, lon: to.lon },
    arrive,
    reading: { lots: to.lots, total: to.total, checkedAt: trip.reading?.checkedAt ?? now, forecast: null },
    warned: true,
    warning: null,
    crowded: false,
  }
}

/** Directions to a carpark in the app the trip was started with. */
export function directionsHref(place: TripPlace, nav: NavApp): string {
  return nav === 'waze' ? wazeHref(place.lat, place.lon) : gmapsHref(place.lat, place.lon)
}

// ---------------------------------------------------------------------------
// Checking
// ---------------------------------------------------------------------------

/**
 * The nearby carparks worth offering, best first: live lots at the good level
 * or above, nearest to the trip's carpark first. `nearby` is an /api/carparks
 * answer centred on the trip's carpark, so its distances are from there.
 */
export function alternativeCandidates(tripId: string, nearby: Carpark[]): Carpark[] {
  return nearby
    .filter((c) => c.id !== tripId && c.lots_available !== null && c.lots_available >= OUTLOOK_GOOD_LOTS)
    .sort((a, b) => a.distance_m - b.distance_m)
    .slice(0, ALTERNATIVE_CANDIDATES)
}

/**
 * The one carpark to offer: the nearest candidate that is not itself forecast
 * to fall below the good level by the arrival time. A candidate with no
 * forecast (a mall, say) goes on its live count.
 */
export function pickAlternative(
  candidates: Carpark[],
  forecasts: Record<string, CarparkForecast>,
  now: number,
): TripAlternative | null {
  for (const c of candidates) {
    if (c.lots_available === null) continue
    const f = readForecast(forecasts[c.id], now)
    if (f && f.lots < OUTLOOK_GOOD_LOTS) continue
    return {
      id: c.id,
      title: c.address,
      lat: c.lat,
      lon: c.lon,
      lots: c.lots_available,
      total: c.total_lots,
      distanceM: c.distance_m,
    }
  }
  return null
}

/**
 * Check the trip once: the live count around its carpark, the forecast for
 * the arrival time and, only when that says nearly full and the trip has not
 * warned yet, one alternative. Null when the live counts could not be read,
 * so the panel keeps what it last knew. Never throws.
 */
export async function checkTrip(
  apiBase: string,
  trip: Trip,
  now: number,
  signal?: AbortSignal,
): Promise<TripCheck | null> {
  let nearby: Carpark[]
  try {
    const params = new URLSearchParams({
      lat: String(trip.carpark.lat),
      lon: String(trip.carpark.lon),
      radius: String(ALTERNATIVE_RADIUS_M),
    })
    const response = await fetch(`${apiBase}/api/carparks?${params.toString()}`, { signal })
    if (!response.ok) return null
    const body: unknown = await response.json()
    if (!Array.isArray(body)) return null
    nearby = body as Carpark[]
  } catch {
    return null
  }

  const own = nearby.find((c) => c.id === trip.carpark.id)
  const lots = typeof own?.lots_available === 'number' ? own.lots_available : null
  const total = typeof own?.total_lots === 'number' ? own.total_lots : (trip.reading?.total ?? null)

  let forecast: ForecastReading | null = null
  if (lots !== null && canForecast(trip, now)) {
    const found = await fetchForecasts(apiBase, [{ id: trip.carpark.id, arrive: trip.arrive }], signal)
    forecast = readForecast(found[trip.carpark.id], now)
  }

  let alternative: TripAlternative | null = null
  if (!trip.warned && forecast && outlookFor(forecast.lots) === 'full') {
    const candidates = alternativeCandidates(trip.carpark.id, nearby)
    if (candidates.length > 0) {
      const found = await fetchForecasts(
        apiBase,
        candidates.map((c) => ({ id: c.id, arrive: trip.arrive })),
        signal,
      )
      alternative = pickAlternative(candidates, found, now)
    }
  }

  const counts: Record<string, number | null> = {}
  for (const c of nearby) counts[c.id] = typeof c.lots_available === 'number' ? c.lots_available : null
  return { reading: { lots, total, checkedAt: now, forecast }, alternative, nearby: counts }
}

// ---------------------------------------------------------------------------
// Storage
// ---------------------------------------------------------------------------

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

function readPlace(v: unknown): TripPlace | null {
  if (!v || typeof v !== 'object') return null
  const { id, title, lat, lon } = v as Record<string, unknown>
  if (typeof id !== 'string' || typeof title !== 'string' || !isNum(lat) || !isNum(lon)) return null
  return { id, title, lat, lon }
}

function readReading(v: unknown): TripReading | null {
  if (!v || typeof v !== 'object') return null
  const { lots, total, checkedAt, forecast } = v as Record<string, unknown>
  if (!isNum(checkedAt)) return null
  let f: ForecastReading | null = null
  if (forecast && typeof forecast === 'object') {
    const { lots: fl, at } = forecast as Record<string, unknown>
    if (isNum(fl) && isNum(at)) f = { lots: fl, at }
  }
  return {
    lots: isNum(lots) ? lots : null,
    total: isNum(total) ? total : null,
    checkedAt,
    forecast: f,
  }
}

function readAlternative(v: unknown): TripAlternative | null {
  const place = readPlace(v)
  if (!place) return null
  const { lots, total, distanceM } = v as Record<string, unknown>
  if (!isNum(lots) || !isNum(distanceM)) return null
  return { ...place, lots, total: isNum(total) ? total : null, distanceM }
}

/** A stored trip, or null when it is missing or malformed. */
export function parseTrip(raw: string | null): Trip | null {
  try {
    const v = JSON.parse(raw ?? 'null') as Record<string, unknown> | null
    if (!v || typeof v !== 'object' || v.v !== VERSION) return null
    const carpark = readPlace(v.carpark)
    if (!carpark || !isNum(v.startedAt) || !isNum(v.arrive)) return null
    return {
      v: VERSION,
      // A trip stored before web push has no id: it gets one now.
      id: typeof v.id === 'string' && /^[A-Za-z0-9_-]{8,64}$/.test(v.id) ? v.id : newTripId(),
      carpark,
      nav: v.nav === 'waze' ? 'waze' : 'gmaps',
      startedAt: v.startedAt,
      arrive: v.arrive,
      reading: readReading(v.reading),
      warned: v.warned === true,
      warning: readAlternative(v.warning),
      crowded: v.crowded === true,
    }
  } catch {
    return null
  }
}

/** The stored trip, if there is one still running; an ended one is cleared. */
export function loadTrip(now: number): Trip | null {
  let trip: Trip | null = null
  try {
    trip = parseTrip(localStorage.getItem(TRIP_KEY))
  } catch {
    return null
  }
  if (trip && isTripOver(trip, now)) {
    saveTrip(null)
    return null
  }
  return trip
}

export function saveTrip(trip: Trip | null): void {
  try {
    if (trip) localStorage.setItem(TRIP_KEY, JSON.stringify(trip))
    else localStorage.removeItem(TRIP_KEY)
  } catch {
    /* storage unavailable: the trip lasts as long as the page */
  }
}
