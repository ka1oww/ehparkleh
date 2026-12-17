import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { TripPanel } from '@/components/TripPanel'
import { TripPushSheet } from '@/components/TripPushSheet'
import { parsePushRecord, pushSupport, resetPushKeyForTests } from './push'
import { useTrip } from './useTrip'
import { saveTrip, startTrip, type Trip } from './trip'

// Web push for Trip mode, from the phone's side: the trip handed to the
// server and taken back, what a notification did applied when the app opens,
// the panel's push line, and the first Go's one-time card.

const MIN = 60_000
const NOW = Date.parse('2026-12-16T09:00:00.000Z')
const API = 'https://api.test'
const place = { id: 'BE3', title: 'Blk 187 Bishan St 13', lat: 1.35, lon: 103.85 }
const alt = { id: 'BE4', title: 'Blk BE4', lat: 1.352, lon: 103.852, lots: 120, total: 300, distanceM: 220 }

let calls: { method: string; url: URL; body: unknown }[]
let world: Record<string, { lots: number; forecast?: number; distance?: number }>
let pushKey: string | null
let records: Map<string, unknown>
let permission: NotificationPermission

const okJson = (data: unknown, status = 200) => ({ ok: status < 300, status, headers: new Headers(), json: async () => data })

const carpark = (id: string, l: { lots: number; distance?: number }) => ({
  id,
  name: null,
  address: id === 'BE3' ? place.title : `Blk ${id}`,
  lat: id === 'BE3' ? place.lat : 1.352,
  lon: id === 'BE3' ? place.lon : 103.852,
  distance_m: l.distance ?? 0,
  lots_available: l.lots,
  total_lots: 300,
  type: 'Multi-storey',
  category: 'HDB',
  rate: { known: false, summary: '', first_hour: null, subsequent_half_hour: null, weekday_raw: null, saturday_raw: null, sunday_ph_raw: null },
  free_parking_info: null,
  sources: [],
  ev: false,
  ev_total: null,
  ev_available: null,
  ev_operators: [],
  ev_max_power_kw: null,
  carwash: false,
  carwash_operator: null,
})

function stubWorld() {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input))
      const method = init?.method ?? 'GET'
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null })
      if (url.pathname === '/api/push/key') return pushKey ? okJson({ public_key: pushKey }) : okJson({ detail: 'off' }, 503)
      if (url.pathname.startsWith('/api/trips/')) return method === 'PUT' ? okJson({ watching: true }) : okJson(null, 204)
      if (url.pathname === '/api/carparks') return okJson(Object.entries(world).map(([id, l]) => carpark(id, l)))
      return okJson({
        forecasts: url.searchParams
          .getAll('carpark')
          .filter((id) => world[id]?.forecast !== undefined)
          .map((id) => ({ carpark: id, lots_available: world[id].forecast, at: url.searchParams.get('arrive') })),
      })
    }),
  )
  // The service worker's records (public/push-sw.js) in Cache Storage.
  vi.stubGlobal('caches', {
    open: async () => ({
      match: async (key: string) => (records.has(key) ? { json: async () => records.get(key) } : undefined),
    }),
    delete: async () => {
      records.clear()
      return true
    },
  })
  const subscription = {
    toJSON: () => ({ endpoint: 'https://web.push.apple.com/abc', keys: { p256dh: 'p', auth: 'a' } }),
  }
  const registration = {
    pushManager: { getSubscription: async () => null, subscribe: vi.fn(async () => subscription) },
  }
  Object.defineProperty(navigator, 'serviceWorker', {
    configurable: true,
    value: { ready: Promise.resolve(registration), addEventListener: () => {}, removeEventListener: () => {} },
  })
  vi.stubGlobal('PushManager', function PushManager() {})
  vi.stubGlobal('isSecureContext', true)
  vi.stubGlobal('Notification', {
    get permission() {
      return permission
    },
    requestPermission: vi.fn(async () => {
      permission = 'granted'
      return permission
    }),
  })
}

const tripCalls = (method: string) => calls.filter((c) => c.method === method && c.url.pathname.startsWith('/api/trips/'))
const panel = () => document.querySelector<HTMLElement>('[data-trip-panel]')
const tick = async (ms: number) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

let prompts: (string | null)[]

function Harness() {
  const t = useTrip(API)
  return (
    <>
      <button
        type="button"
        onClick={() => {
          prompts.push(t.push.takeFirstGoPrompt())
          t.start({ carpark: place, nav: 'gmaps', distanceM: 1000 })
        }}
      >
        Go
      </button>
      {t.trip && (
        <TripPanel
          trip={t.trip}
          now={t.now}
          onEnd={t.end}
          onSwitch={t.switchToOffer}
          onDismiss={t.dismissOffer}
          push={{
            status: t.push.status,
            onEnable: () => void t.push.enable(),
            directionsPrompt: t.push.directionsPrompt,
            onDirections: t.push.clearDirectionsPrompt,
          }}
        />
      )}
    </>
  )
}

async function open() {
  const view = render(<Harness />)
  await tick(0)
  return view
}

async function go() {
  const view = await open()
  fireEvent.click(screen.getByRole('button', { name: 'Go' }))
  await tick(0)
  return view
}

function storedTrip(over: Partial<Trip> = {}): Trip {
  const t = { ...(startTrip({ carpark: place, nav: 'gmaps', distanceM: 1000 }, NOW) as Trip), ...over }
  saveTrip(t)
  return t
}

beforeEach(() => {
  vi.useFakeTimers({ now: NOW })
  localStorage.clear()
  resetPushKeyForTests()
  world = { BE3: { lots: 140, forecast: 120 } }
  pushKey = 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U'
  records = new Map()
  permission = 'granted'
  prompts = []
  stubWorld()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  Reflect.deleteProperty(navigator, 'serviceWorker')
})

describe('handing the trip to the server', () => {
  it('puts the trip on Go, with the subscription, carpark, arrival and maps app only', async () => {
    await go()
    const [put] = tripCalls('PUT')
    expect(put.body).toEqual({
      subscription: { endpoint: 'https://web.push.apple.com/abc', keys: { p256dh: 'p', auth: 'a' } },
      carpark: 'BE3',
      arrive: NOW + 10 * MIN,
      nav: 'gmaps',
    })
    expect(put.url.pathname).toMatch(/^\/api\/trips\/[A-Za-z0-9_-]{8,64}$/)
    // Being watched needs no line on the panel.
    expect(document.querySelector('[data-trip-push]')).toBeNull()
  })

  it('takes it back once the app shows the warning itself, so the banner never repeats it', async () => {
    world = { BE3: { lots: 8, forecast: 3 }, BE4: { lots: 120, distance: 220 } }
    await go()
    expect(document.querySelector('[data-trip-warning]')).not.toBeNull()
    await tick(0)
    // Whichever order the hand-over and the take-back went in, the last word
    // the server heard for this trip is the take-back.
    const id = tripCalls('PUT')[0]?.url.pathname
    const last = calls.filter((c) => c.url.pathname === id).at(-1)
    expect(id).toBeDefined()
    expect(last?.method).toBe('DELETE')
  })

  it('takes it back on End, and a new Go hands over the new trip instead', async () => {
    await go()
    const first = tripCalls('PUT')[0].url.pathname
    fireEvent.click(screen.getByRole('button', { name: 'Go' }))
    await tick(0)
    expect(tripCalls('DELETE').map((c) => c.url.pathname)).toEqual([first])
    const second = tripCalls('PUT')[1].url.pathname
    expect(second).not.toBe(first)
    fireEvent.click(screen.getByRole('button', { name: /End trip/ }))
    await tick(0)
    expect(tripCalls('DELETE').map((c) => c.url.pathname)).toEqual([first, second])
  })

  it('hands an unwarned trip back when the app opens again (the server forgets on restart)', async () => {
    const t = storedTrip()
    await open()
    expect(tripCalls('PUT').map((c) => c.url.pathname)).toEqual([`/api/trips/${t.id}`])
  })

  it('stays quiet where the server is not set up', async () => {
    pushKey = null
    await go()
    expect(tripCalls('PUT')).toHaveLength(0)
    expect(document.querySelector('[data-trip-push]')).toBeNull()
    expect(prompts).toEqual([null])
  })
})

describe('what the notification did', () => {
  it('takes a tapped switch when the app next opens, and does not hand the trip back', async () => {
    const t = storedTrip()
    records.set(`/__push/trip/${t.id}`, { trip: t.id, kind: 'switch', to: alt, nav: 'gmaps', tapped: true })
    await open()
    expect(panel()?.textContent).toContain('Blk BE4')
    expect(document.querySelector('[data-trip-warning]')).toBeNull()
    expect(tripCalls('PUT')).toHaveLength(0)
  })

  it('shows an untapped offer on the panel, the same as the banner', async () => {
    world = { BE3: { lots: 8, forecast: 3 }, BE4: { lots: 120, distance: 220 } }
    const t = storedTrip()
    records.set(`/__push/trip/${t.id}`, { trip: t.id, kind: 'switch', to: alt, nav: 'gmaps', tapped: false })
    await open()
    expect(document.querySelector('[data-trip-warning]')?.textContent).toContain('Blk BE4 has 120 lots now, 220 m away.')
  })

  it('shows the heads-up on the panel after a heads-up banner', async () => {
    world = { BE3: { lots: 8, forecast: 3 } }
    const t = storedTrip()
    records.set(`/__push/trip/${t.id}`, { trip: t.id, kind: 'crowded', to: null, nav: 'gmaps', tapped: false })
    await open()
    expect(document.querySelector('[data-trip-crowded]')?.textContent).toContain(
      'Car parks nearby are filling up too. Allow extra time to find a lot.',
    )
  })
})

describe('asking', () => {
  it('asks on the first Go only, and the panel offers "Warn me in Maps" after Not now', async () => {
    permission = 'default'
    await go()
    expect(prompts).toEqual(['ask'])
    expect(tripCalls('PUT')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Go' }))
    await tick(0)
    expect(prompts).toEqual(['ask', null])

    fireEvent.click(screen.getByRole('button', { name: 'Warn me in Maps' }))
    await tick(0)
    expect(tripCalls('PUT')).toHaveLength(1)
    expect(document.querySelector('[data-trip-push]')).toBeNull()
  })

  it('says warnings show only while open after Don\'t Allow', async () => {
    permission = 'denied'
    await go()
    expect(prompts).toEqual([null])
    expect(document.querySelector('[data-trip-push="open-only"]')?.textContent).toBe(
      'Warnings show only while EhParkLeh is open.',
    )
  })

  it('on an iPhone in a Safari tab, shows the Home Screen hint once instead', async () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(
      'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1',
    )
    expect(pushSupport()).toBe('needs-home-screen')
    await go()
    fireEvent.click(screen.getByRole('button', { name: 'Go' }))
    await tick(0)
    expect(prompts).toEqual(['home-screen', null])
    expect(document.querySelector('[data-trip-push="open-only"]')).not.toBeNull()
  })
})

describe('TripPushSheet', () => {
  const card = { kind: 'ask' as const, href: 'https://www.google.com/maps/dir/?api=1&destination=1.35,103.85', title: place.title }

  it('Not now opens the directions as a plain link', () => {
    const onClose = vi.fn()
    render(<TripPushSheet card={card} onEnable={async () => true} onClose={onClose} />)
    const notNow = screen.getByRole('link', { name: 'Not now' })
    expect(notNow).toHaveAttribute('href', card.href)
    fireEvent.click(notNow)
    expect(onClose).toHaveBeenCalled()
  })

  it.each(['ask', 'home-screen'] as const)('a tap on the backdrop does not close the %s card', (kind) => {
    const onClose = vi.fn()
    render(<TripPushSheet card={{ ...card, kind }} onEnable={async () => true} onClose={onClose} />)
    fireEvent.click(screen.getByRole('dialog').parentElement as HTMLElement)
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('Turn on asks, then opens the directions, or offers one big button if that is blocked', async () => {
    vi.useRealTimers()
    const onEnable = vi.fn(async () => true)
    vi.stubGlobal('open', vi.fn(() => null))
    render(<TripPushSheet card={card} onEnable={onEnable} onClose={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Turn on warnings' }))
    const big = await screen.findByRole('link', { name: `Open directions to ${place.title}` })
    expect(onEnable).toHaveBeenCalled()
    expect(big).toHaveAttribute('href', card.href)
  })
})

describe('parsePushRecord', () => {
  it('reads what push-sw.js writes, and refuses anything else', () => {
    expect(parsePushRecord({ trip: 't1', kind: 'switch', to: alt, nav: 'waze', tapped: true })).toEqual({
      trip: 't1',
      kind: 'switch',
      to: alt,
      nav: 'waze',
      tapped: true,
      kept: false,
    })
    expect(parsePushRecord({ trip: 't1', kind: 'switch', to: null, nav: 'gmaps' })).toBeNull()
    expect(parsePushRecord({ trip: 't1', kind: 'other' })).toBeNull()
    expect(parsePushRecord('nope')).toBeNull()
  })
})
