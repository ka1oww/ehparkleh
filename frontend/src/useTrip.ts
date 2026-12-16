import { useCallback, useEffect, useRef, useState } from 'react'
import {
  applyCheck,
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

export interface TripControls {
  trip: Trip | null
  /** The time the panel should read the trip at; moves on every check. */
  now: number
  start: (start: TripStart) => void
  end: () => void
  /** Take the offered carpark. The caller opens the directions. */
  switchToOffer: () => void
  dismissOffer: () => void
}

export function useTrip(apiBase: string): TripControls {
  const [trip, setTrip] = useState<Trip | null>(() => loadTrip(Date.now()))
  const [now, setNow] = useState(() => Date.now())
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

  // One check at once for a new (or restored, or switched) trip, then one a
  // minute while the page is visible. Coming back from Maps checks at once if
  // the last check is a minute old, and ends a trip whose time is up.
  const tripKey = trip ? `${trip.carpark.id}|${trip.startedAt}|${trip.arrive}` : null
  useEffect(() => {
    if (tripKey === null) return
    runCheck()
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'hidden') runCheck()
    }, TRIP_REFRESH_MS)
    const onReturn = () => {
      if (document.visibilityState === 'hidden') return
      const t = tripRef.current
      if (!t) return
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
  }, [tripKey, runCheck])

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

  return { trip, now, start, end, switchToOffer, dismissOffer }
}
