import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchPushKey,
  homeHintShown,
  markHomeHintShown,
  markPushAsked,
  notificationPermission,
  pushAsked,
  pushSupport,
  readPushRecord,
  clearPushRecords,
  requestPushPermission,
  unwatchTrip,
  watchTrip,
} from './push'
import {
  applyCheck,
  applyPushRecord,
  checkTrip,
  dismissWarning,
  isTripOver,
  loadTrip,
  saveTrip,
  startTrip,
  switchTrip,
  TRIP_REFRESH_MS,
  tripEndsAt,
  type Trip,
  type TripStart,
} from './trip'

// The running trip: kept in localStorage so it survives the trip out to Maps
// and a reload, checked about once a minute while the page is visible (and at
// once on coming back to it), and ended by itself 15 minutes after the
// expected arrival. See trip.ts for what a check does.
//
// Where the phone allows notifications, the trip is also handed to the server,
// which warns by notification while the app is closed (push.ts). The hook
// keeps the two in step: what the notification did is applied here when the
// app is next opened, and the server is told to stop once the trip has warned
// or ended, so the driver never gets the warning twice.

/**
 * Web push for the running trip, as the panel shows it.
 *  - watching: the server is watching; the warning can come while the app is closed.
 *  - ask: the driver said Not now; the panel offers "Warn me in Maps".
 *  - open-only: refused, or this phone cannot; warnings come only while the app is open.
 *  - none: nothing to say (the server is not set up, or it is still being asked).
 */
export type TripPushStatus = 'watching' | 'ask' | 'open-only' | 'none'

/** The one-time card the first Go shows, if any. */
export type FirstGoPrompt = 'ask' | 'home-screen' | null

const DIRECTIONS_PARAM = 'trip'

/** Opened from a tapped notification that could not open the maps app itself. */
function takeDirectionsFlag(): boolean {
  if (typeof window === 'undefined') return false
  try {
    const url = new URL(window.location.href)
    if (url.searchParams.get(DIRECTIONS_PARAM) !== 'directions') return false
    url.searchParams.delete(DIRECTIONS_PARAM)
    window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash)
    return true
  } catch {
    return false
  }
}

export interface TripControls {
  trip: Trip | null
  /** The time the panel should read the trip at; moves on every check. */
  now: number
  start: (start: TripStart) => void
  end: () => void
  /** Take the offered carpark. The caller opens the directions. */
  switchToOffer: () => void
  dismissOffer: () => void
  push: {
    status: TripPushStatus
    /**
     * The card the next Go should show, once ever: the "Warn me in Maps?" ask,
     * or on an iPhone in a Safari tab the "add to Home Screen first" hint.
     * Reading it marks it as had.
     */
    takeFirstGoPrompt: () => FirstGoPrompt
    /** Ask for notifications (from the driver's tap) and watch the trip. True if allowed. */
    enable: () => Promise<boolean>
    /**
     * Opened from a tapped notification on a phone that would not open the
     * maps app by itself: the panel offers one large directions button.
     */
    directionsPrompt: boolean
    clearDirectionsPrompt: () => void
  }
}

export function useTrip(apiBase: string): TripControls {
  const [trip, setTrip] = useState<Trip | null>(() => loadTrip(Date.now()))
  const [now, setNow] = useState(() => Date.now())
  const [serverReady, setServerReady] = useState<boolean | null>(null)
  const [permission, setPermission] = useState(notificationPermission)
  const [watchedId, setWatchedId] = useState<string | null>(null)
  const [directionsPrompt, setDirectionsPrompt] = useState(takeDirectionsFlag)
  // The timers below read the trip through this, so they never act on an old
  // one. Kept in step before any of them runs.
  const tripRef = useRef(trip)
  useEffect(() => {
    tripRef.current = trip
    saveTrip(trip)
  }, [trip])

  const checkRef = useRef<AbortController | null>(null)
  const runCheck = useCallback(() => {
    const t = tripRef.current
    if (!t) return
    const at = Date.now()
    setNow(at)
    if (isTripOver(t, at)) {
      setTrip(null)
      return
    }
    checkRef.current?.abort()
    const ac = new AbortController()
    checkRef.current = ac
    void checkTrip(apiBase, t, at, ac.signal).then((check) => {
      if (ac.signal.aborted || !check) return
      // Only the trip this check was for may take its answer: an End, a
      // switch or a new Go in the meantime wins.
      setTrip((cur) =>
        cur &&
        cur.carpark.id === t.carpark.id &&
        cur.startedAt === t.startedAt &&
        cur.arrive === t.arrive
          ? applyCheck(cur, check)
          : cur,
      )
      setNow(Date.now())
    })
  }, [apiBase])

  // What the notification did for this trip, if one came: applied once, and
  // harmless to apply again.
  const syncPush = useCallback(() => {
    const t = tripRef.current
    if (!t) return
    void readPushRecord(t.id).then((record) => {
      if (!record) return
      setTrip((cur) => (cur && cur.id === record.trip ? applyPushRecord(cur, record, Date.now()) : cur))
      setNow(Date.now())
    })
  }, [])

  // One check at once for a new (or restored, or switched) trip, then one a
  // minute while the page is visible. Coming back from Maps checks at once if
  // the last check is a minute old, and ends a trip whose time is up.
  const tripKey = trip ? `${trip.carpark.id}|${trip.startedAt}|${trip.arrive}` : null
  useEffect(() => {
    if (tripKey === null) return
    syncPush()
    runCheck()
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'hidden') runCheck()
    }, TRIP_REFRESH_MS)
    const onReturn = () => {
      if (document.visibilityState === 'hidden') return
      const t = tripRef.current
      if (!t) return
      syncPush()
      const at = Date.now()
      const last = t.reading?.checkedAt ?? 0
      if (isTripOver(t, at) || at - last >= TRIP_REFRESH_MS) runCheck()
      else setNow(at)
    }
    document.addEventListener('visibilitychange', onReturn)
    window.addEventListener('pageshow', onReturn)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onReturn)
      window.removeEventListener('pageshow', onReturn)
      checkRef.current?.abort()
    }
  }, [tripKey, runCheck, syncPush])

  // A notification arriving while the app is open is applied at once.
  useEffect(() => {
    if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return
    const sw = navigator.serviceWorker
    const onMessage = (event: MessageEvent) => {
      if ((event.data as { type?: unknown } | null)?.type === 'ehparkleh-push') syncPush()
    }
    sw.addEventListener('message', onMessage)
    return () => sw.removeEventListener('message', onMessage)
  }, [syncPush])

  // Whether the server can send warnings at all, asked once.
  useEffect(() => {
    let live = true
    void fetchPushKey(apiBase).then((key) => {
      if (live) setServerReady(key !== null)
    })
    return () => {
      live = false
    }
  }, [apiBase])

  // The server stops watching a trip once it has warned (here or by
  // notification), ended, or been replaced by a new Go. Runs before the
  // effect below hands over a new trip.
  const heldRef = useRef<string | null>(null)
  const tripId = trip?.id ?? null
  const tripWarned = trip?.warned ?? false
  useEffect(() => {
    const held = heldRef.current
    if (held && (held !== tripId || tripWarned)) {
      heldRef.current = null
      void unwatchTrip(apiBase, held)
    }
    if (tripId === null) void clearPushRecords()
  }, [apiBase, tripId, tripWarned])

  // Hand the trip to the server to watch, at Go and again each time the app
  // opens with the trip still unwarned (the server keeps trips in memory only).
  const canWatch = tripId !== null && !tripWarned && permission === 'granted' && serverReady === true
  useEffect(() => {
    if (!canWatch) return
    const t = tripRef.current
    if (!t) return
    let live = true
    heldRef.current = t.id
    void (async () => {
      // A notification already came for this trip: it is applied by syncPush,
      // and the trip is not handed back (the server may have restarted and
      // forgotten it warned).
      if ((await readPushRecord(t.id)) || !live) return
      const ok = await watchTrip(apiBase, t)
      if (live) {
        setWatchedId(ok ? t.id : null)
      } else if (ok && heldRef.current !== t.id) {
        // The trip warned, ended or was replaced while the hand-over was on
        // its way, and its take-back went first: take it back again.
        void unwatchTrip(apiBase, t.id)
      }
    })()
    return () => {
      live = false
    }
  }, [apiBase, canWatch, tripId])

  const takeFirstGoPrompt = useCallback((): FirstGoPrompt => {
    if (serverReady !== true) return null
    const support = pushSupport()
    if (support === 'ok' && notificationPermission() === 'default' && !pushAsked()) {
      markPushAsked()
      return 'ask'
    }
    if (support === 'needs-home-screen' && !homeHintShown()) {
      markHomeHintShown()
      return 'home-screen'
    }
    return null
  }, [serverReady])

  const enable = useCallback(async () => {
    markPushAsked()
    const result = await requestPushPermission()
    if (result !== 'unsupported') setPermission(result)
    return result === 'granted'
  }, [])

  const clearDirectionsPrompt = useCallback(() => setDirectionsPrompt(false), [])

  let pushStatus: TripPushStatus = 'none'
  if (trip && !trip.warned && serverReady === true) {
    const support = pushSupport()
    if (watchedId === trip.id) pushStatus = 'watching'
    else if (support === 'ok' && permission === 'default') pushStatus = 'ask'
    else if (support !== 'ok' || permission === 'denied') pushStatus = 'open-only'
  }

  // Ending by itself, even with no check due.
  const endsAt = trip ? tripEndsAt(trip) : null
  useEffect(() => {
    if (endsAt === null) return
    const timer = window.setTimeout(() => setTrip(null), Math.max(0, endsAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [endsAt])

  const start = useCallback((s: TripStart) => {
    const at = Date.now()
    const next = startTrip(s, at)
    if (!next) return
    setNow(at)
    setTrip(next)
  }, [])

  const end = useCallback(() => setTrip(null), [])

  const switchToOffer = useCallback(() => {
    setTrip((cur) => (cur?.warning ? switchTrip(cur, cur.warning, Date.now()) : cur))
  }, [])

  const dismissOffer = useCallback(() => {
    setTrip((cur) => (cur ? dismissWarning(cur) : cur))
  }, [])

  return {
    trip,
    now,
    start,
    end,
    switchToOffer,
    dismissOffer,
    push: { status: pushStatus, takeFirstGoPrompt, enable, directionsPrompt, clearDirectionsPrompt },
  }
}
