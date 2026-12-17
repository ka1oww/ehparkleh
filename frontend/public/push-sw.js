/* EhParkLeh web push, for Trip mode.
 *
 * Loaded into the Workbox service worker with importScripts (vite.config.ts),
 * so it runs even while the app is closed. The server sends at most one
 * notification per trip (backend/trip_watch.py). This file shows it, and
 * handles the tap without opening the app where the phone allows it:
 *
 *   switch   "X likely full. Y has N lots, D away. Tap to go there instead."
 *            A tap records the switch for the app and opens the directions to
 *            Y straight away. Where the phone will not open the maps app from
 *            here, it opens EhParkLeh on a single "Open directions" button.
 *   crowded  "X likely full. Car parks nearby are filling up too."
 *            A tap opens the trip in EhParkLeh.
 *
 * What happened is left for the app in Cache Storage (see src/push.ts), so the
 * Trip panel catches up the next time it is opened: the switch is applied, or
 * the warning counts as shown, and the trip never warns twice.
 */

const PUSH_CACHE = 'ehparkleh-push'
const RECORD_PREFIX = '/__push/trip/'

async function putRecord(record) {
  const cache = await caches.open(PUSH_CACHE)
  await cache.put(
    RECORD_PREFIX + encodeURIComponent(record.trip),
    new Response(JSON.stringify(record), { headers: { 'content-type': 'application/json' } }),
  )
}

// Kept in step with src/navLinks.ts.
function directionsUrl(to, nav) {
  return nav === 'waze'
    ? `https://www.waze.com/ul?ll=${to.lat},${to.lon}&navigate=yes`
    : `https://www.google.com/maps/dir/?api=1&destination=${to.lat},${to.lon}`
}

function readPayload(event) {
  try {
    const data = event.data ? event.data.json() : null
    if (data && data.v === 1 && typeof data.trip === 'string' && typeof data.title === 'string') return data
  } catch {
    /* not ours */
  }
  return null
}

self.addEventListener('push', (event) => {
  const data = readPayload(event)
  event.waitUntil(
    (async () => {
      // Every push must show a notification, or the browser may stop
      // delivering them, so an unreadable one still shows a plain line.
      if (!data) {
        await self.registration.showNotification('EhParkLeh', { body: 'Open EhParkLeh to check your trip.' })
        return
      }
      await putRecord({ trip: data.trip, kind: data.kind, to: data.to || null, nav: data.nav, tapped: false })
      // An open app applies it at once (src/useTrip.ts).
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      for (const client of windows) client.postMessage({ type: 'ehparkleh-push', trip: data.trip })
      const options = {
        body: data.body,
        tag: `trip-${data.trip}`,
        icon: '/icons/pwa-192.png',
        data,
      }
      const maxActions = (self.Notification && self.Notification.maxActions) || 0
      if (data.kind === 'switch' && maxActions >= 2) {
        options.actions = [
          { action: 'go', title: 'Go there' },
          { action: 'keep', title: 'Keep going' },
        ]
      }
      await self.registration.showNotification(data.title, options)
    })(),
  )
})

async function openApp(path) {
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
  for (const client of windows) {
    if ('focus' in client) {
      if (path !== '/' && 'navigate' in client) await client.navigate(path).catch(() => undefined)
      return client.focus()
    }
  }
  return self.clients.openWindow(path)
}

self.addEventListener('notificationclick', (event) => {
  const data = event.notification.data
  event.notification.close()
  if (!data || typeof data.trip !== 'string') {
    event.waitUntil(openApp('/'))
    return
  }
  event.waitUntil(
    (async () => {
      if (data.kind === 'switch' && data.to && event.action !== 'keep') {
        await putRecord({ trip: data.trip, kind: 'switch', to: data.to, nav: data.nav, tapped: true })
        try {
          // Straight to the maps app, with no EhParkLeh screen in between.
          await self.clients.openWindow(directionsUrl(data.to, data.nav))
          return
        } catch {
          // This phone will not open it from here: one tap in the app instead.
          await openApp('/?trip=directions')
          return
        }
      }
      if (event.action === 'keep') {
        await putRecord({ trip: data.trip, kind: data.kind, to: data.to || null, nav: data.nav, tapped: false, kept: true })
        return
      }
      await openApp('/')
    })(),
  )
})
