// Web push for Trip mode: the warning reaches the driver while the app is
// closed.
//
// After Go, a phone that allows notifications hands its trip to the server
// (PUT /api/trips/{id}): the push subscription, the carpark and the expected
// arrival, nothing else and no location. The server checks it once a minute
// with the same rule as the Trip panel and sends at most one notification
// (backend/trip_watch.py). public/push-sw.js shows it and handles the tap,
// leaving a record of what happened in Cache Storage for the app to read
// (readPushRecord below), so the panel catches up when the app is next opened.
//
// Everything here fails quietly: where push is refused, unsupported, or not set
// up on the server, Trip mode works in the page exactly as before.

import { isIOS, isStandalone } from './useInstallPrompt'
import type { NavApp, Trip, TripAlternative } from './trip'

/** Where push stands on this device, before asking the server anything. */
export type PushSupport =
  /** This browser can receive web push. */
  | 'ok'
  /** iPhone or iPad in a Safari tab: push needs the Home Screen app first. */
  | 'needs-home-screen'
  /** No web push here (an old iOS, an in-app browser, a native shell). */
  | 'unsupported'

export function pushSupport(): PushSupport {
  if (typeof window === 'undefined') return 'unsupported'
  const capable =
    'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && window.isSecureContext
  if (capable) {
    // Safari exposes the APIs in a tab, but only a Home Screen app gets pushes.
    if (isIOS() && !isStandalone()) return 'needs-home-screen'
    return 'ok'
  }
  if (isIOS() && !isStandalone()) return 'needs-home-screen'
  return 'unsupported'
}

export function notificationPermission(): NotificationPermission | 'unsupported' {
  return typeof Notification === 'undefined' ? 'unsupported' : Notification.permission
}

// ---------------------------------------------------------------------------
// The one-time ask
// ---------------------------------------------------------------------------

const ASKED_KEY = 'ehparkleh:push-asked'
const HOME_HINT_KEY = 'ehparkleh:push-home-hint'

function readFlag(key: string): boolean {
  try {
    return localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

function setFlag(key: string): void {
  try {
    localStorage.setItem(key, '1')
  } catch {
    /* storage unavailable: the ask may come back, which is harmless */
  }
}

/** Whether the first Go's "Warn me in Maps?" card has had its turn. */
export const pushAsked = () => readFlag(ASKED_KEY)
export const markPushAsked = () => setFlag(ASKED_KEY)
/** Whether the iPhone "add to Home Screen first" card has had its turn. */
export const homeHintShown = () => readFlag(HOME_HINT_KEY)
export const markHomeHintShown = () => setFlag(HOME_HINT_KEY)

// ---------------------------------------------------------------------------
// Server
// ---------------------------------------------------------------------------

let keyRequest: Promise<string | null> | null = null

/**
 * The server's public key, or null when web push is not set up there. Asked
 * once per page load; a failed request is asked again next time.
 */
export function fetchPushKey(apiBase: string): Promise<string | null> {
  keyRequest ??= (async () => {
    try {
      const response = await fetch(`${apiBase}/api/push/key`)
      if (!response.ok) return null
      const body = (await response.json()) as { public_key?: unknown }
      return typeof body.public_key === 'string' && body.public_key ? body.public_key : null
    } catch {
      keyRequest = null
      return null
    }
  })()
  return keyRequest
}

/** Test hook: forget the cached key request. */
export function resetPushKeyForTests(): void {
  keyRequest = null
}

function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
  const padded = base64url.replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(base64url.length / 4) * 4, '=')
  const raw = atob(padded)
  const out = new Uint8Array(new ArrayBuffer(raw.length))
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

/**
 * This device's push subscription, made if needed. Null when notifications
 * are not allowed or anything fails. Never prompts: the prompt belongs to the
 * driver's tap (requestPushPermission).
 */
export async function getSubscription(apiBase: string): Promise<PushSubscription | null> {
  if (pushSupport() !== 'ok' || notificationPermission() !== 'granted') return null
  try {
    const key = await fetchPushKey(apiBase)
    if (!key) return null
    const registration = await navigator.serviceWorker.ready
    const existing = await registration.pushManager.getSubscription()
    if (existing) return existing
    return await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) })
  } catch {
    return null
  }
}

/** Ask for notifications. Call only from the driver's tap. */
export async function requestPushPermission(): Promise<NotificationPermission | 'unsupported'> {
  if (typeof Notification === 'undefined') return 'unsupported'
  try {
    return await Notification.requestPermission()
  } catch {
    return Notification.permission
  }
}

/**
 * Hand the trip to the server to watch. True when it is being watched; false
 * when push is off, the server is not set up, or the trip has already warned.
 */
export async function watchTrip(apiBase: string, trip: Trip): Promise<boolean> {
  if (trip.warned) return false
  const subscription = await getSubscription(apiBase)
  if (!subscription) return false
  try {
    const response = await fetch(`${apiBase}/api/trips/${encodeURIComponent(trip.id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        subscription: subscription.toJSON(),
        carpark: trip.carpark.id,
        arrive: trip.arrive,
        nav: trip.nav,
      }),
    })
    if (!response.ok) return false
    const body = (await response.json()) as { watching?: unknown }
    return body.watching === true
  } catch {
    return false
  }
}

/** Stop the server watching a trip: it ended, or the app warned itself. */
export async function unwatchTrip(apiBase: string, tripId: string): Promise<void> {
  try {
    await fetch(`${apiBase}/api/trips/${encodeURIComponent(tripId)}`, { method: 'DELETE', keepalive: true })
  } catch {
    /* the server forgets it by itself 15 minutes after the arrival */
  }
}

// ---------------------------------------------------------------------------
// What the notification did, left by public/push-sw.js
// ---------------------------------------------------------------------------

export const PUSH_CACHE = 'ehparkleh-push'
const RECORD_PREFIX = '/__push/trip/'

export interface PushRecord {
  trip: string
  kind: 'switch' | 'crowded'
  /** The carpark offered, for a switch. */
  to: TripAlternative | null
  nav: NavApp
  /** The driver tapped the banner (or its Go there button): switch the trip. */
  tapped: boolean
  /** The driver chose Keep going on the banner. */
  kept?: boolean
}

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** A record as push-sw.js wrote it, or null when it is not one. */
export function parsePushRecord(v: unknown): PushRecord | null {
  if (!v || typeof v !== 'object') return null
  const r = v as Record<string, unknown>
  if (typeof r.trip !== 'string' || (r.kind !== 'switch' && r.kind !== 'crowded')) return null
  let to: TripAlternative | null = null
  if (r.to && typeof r.to === 'object') {
    const t = r.to as Record<string, unknown>
    if (
      typeof t.id === 'string' &&
      typeof t.title === 'string' &&
      isNum(t.lat) &&
      isNum(t.lon) &&
      isNum(t.lots) &&
      isNum(t.distanceM)
    ) {
      to = { id: t.id, title: t.title, lat: t.lat, lon: t.lon, lots: t.lots, total: isNum(t.total) ? t.total : null, distanceM: t.distanceM }
    }
  }
  if (r.kind === 'switch' && !to) return null
  return {
    trip: r.trip,
    kind: r.kind,
    to,
    nav: r.nav === 'waze' ? 'waze' : 'gmaps',
    tapped: r.tapped === true,
    kept: r.kept === true,
  }
}

/** What the notification did for this trip, if it came. Never throws. */
export async function readPushRecord(tripId: string): Promise<PushRecord | null> {
  if (typeof caches === 'undefined') return null
  try {
    const cache = await caches.open(PUSH_CACHE)
    const hit = await cache.match(RECORD_PREFIX + encodeURIComponent(tripId))
    return hit ? parsePushRecord(await hit.json()) : null
  } catch {
    return null
  }
}

/** Clear every record: the trip they were for has ended. */
export async function clearPushRecords(): Promise<void> {
  if (typeof caches === 'undefined') return
  try {
    await caches.delete(PUSH_CACHE)
  } catch {
    /* nothing to clear */
  }
}
