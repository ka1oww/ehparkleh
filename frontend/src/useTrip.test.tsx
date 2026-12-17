import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { TripPanel } from '@/components/TripPanel'
import { useTrip } from './useTrip'
import { TRIP_KEY } from './trip'

// The trip lifecycle end to end, through the hook and the panel: start,
// refresh, the one warning, switch, end, expiry, and persistence, against a
// fake backend and a fake clock.

const MIN = 60_000
// 5.00pm Singapore time. A trip 1 km away arrives at 5.10pm and ends at 5.25pm.
const NOW = Date.parse('2026-12-16T09:00:00.000Z')
const API = 'https://api.test'

const place = { id: 'BE3', title: 'Blk 187 Bishan St 13', lat: 1.35, lon: 103.85 }

type Lot = { lots: number | null; forecast?: number; distance?: number; total?: number | null }
let world: Record<string, Lot>
let calls: URL[]

const carpark = (id: string, l: Lot) => ({
  id,
  name: null,
  address: id === 'BE3' ? place.title : `Blk ${id}`,
  lat: id === 'BE3' ? place.lat : 1.352,
  lon: id === 'BE3' ? place.lon : 103.852,
  distance_m: l.distance ?? 0,
  lots_available: l.lots,
  total_lots: l.total === undefined ? 300 : l.total,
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

const okJson = (data: unknown) => ({ ok: true, status: 200, headers: new Headers(), json: async () => data })

function stubBackend() {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input))
      calls.push(url)
      if (url.pathname === '/api/carparks') {
        return okJson(Object.entries(world).map(([id, l]) => carpark(id, l)))
      }
      const at = url.searchParams.get('arrive') ?? ''
      return okJson({
        forecasts: url.searchParams
          .getAll('carpark')
          .filter((id) => world[id]?.forecast !== undefined)
          .map((id) => ({ carpark: id, lots_available: world[id].forecast, at })),
      })
    }),
  )
}

const carparkCalls = () => calls.filter((u) => u.pathname === '/api/carparks')
const forecastCalls = () => calls.filter((u) => u.pathname === '/api/forecast')

function Harness() {
  const t = useTrip(API)
  return (
    <>
      <button
        type="button"
        onClick={() =>
          t.start({
            carpark: place,
            nav: 'gmaps',
            distanceM: 1000,
            reading: { lots: 150, total: 300, checkedAt: Date.now(), forecast: null },
          })
        }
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
        />
      )}
    </>
  )
}

const panel = () => document.querySelector<HTMLElement>('[data-trip-panel]')
const outlook = () => panel()?.dataset.outlook
const count = () => panel()?.querySelector('[data-led-tile]')?.textContent ?? ''
const warning = () => document.querySelector('[data-trip-warning]')
const tick = async (ms: number) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

let visibility: DocumentVisibilityState = 'visible'

beforeEach(() => {
  vi.useFakeTimers({ now: NOW })
  localStorage.clear()
  visibility = 'visible'
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
  world = { BE3: { lots: 140, forecast: 120 } }
  stubBackend()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

async function go() {
  const view = render(<Harness />)
  fireEvent.click(screen.getByRole('button', { name: 'Go' }))
  await tick(0)
  return view
}

describe('Trip mode', () => {
  it('starts on Go with the card count, then checks at once: live count and arrival forecast', async () => {
    await go()
    expect(panel()).not.toBeNull()
    expect(panel()?.textContent).toContain('Blk 187 Bishan St 13')
    expect(panel()?.textContent).toContain('Arriving about 5.10pm')
    expect(count()).toContain('140')
    expect(outlook()).toBe('good')
    expect(panel()?.querySelector('[data-trip-outlook]')?.textContent).toBe(
      'Looking good, forecast about 120 thenFORECAST',
    )
    expect(carparkCalls()).toHaveLength(1)
    expect(Date.parse(forecastCalls()[0].searchParams.get('arrive') ?? '')).toBe(NOW + 10 * MIN)
    expect(JSON.parse(localStorage.getItem(TRIP_KEY) ?? 'null')?.carpark.id).toBe('BE3')
  })

  it('refreshes about once a minute and turns amber, then red, as the forecast falls', async () => {
    await go()
    world.BE3 = { lots: 30, forecast: 12 }
    await tick(MIN)
    expect(carparkCalls()).toHaveLength(2)
    expect(count()).toContain('030')
    expect(outlook()).toBe('filling')

    world.BE3 = { lots: 8, forecast: 4 }
    await tick(MIN)
    expect(carparkCalls()).toHaveLength(3)
    expect(outlook()).toBe('full')
    // Nowhere else to go: red, and the one warning is the heads-up instead.
    expect(warning()).toBeNull()
    expect(document.querySelector('[data-trip-crowded]')?.textContent).toContain(
      'Car parks nearby are filling up too. Allow extra time to find a lot.',
    )
  })

  it('warns once when nearly full, offering the nearest carpark with live lots', async () => {
    world = {
      BE3: { lots: 8, forecast: 3 },
      BE4: { lots: 120, distance: 220 },
      BE5: { lots: 300, distance: 450 },
    }
    await go()
    expect(outlook()).toBe('full')
    expect(warning()?.textContent).toContain('Likely full when you arrive')
    expect(warning()?.textContent).toContain('Blk BE4 has 120 lots now, 220 m away.')
    const switchLink = screen.getByRole('link', { name: 'Switch to Blk BE4 and get directions' })
    expect(switchLink).toHaveAttribute('href', 'https://www.google.com/maps/dir/?api=1&destination=1.352,103.852')

    // Still on screen after the next check, and still the one warning.
    await tick(MIN)
    expect(document.querySelectorAll('[data-trip-warning]')).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: 'Keep going' }))
    expect(warning()).toBeNull()
    const asked = forecastCalls().length
    await tick(3 * MIN)
    // Still nearly full, but the trip has had its warning: none comes back,
    // and no alternatives are even looked for.
    expect(outlook()).toBe('full')
    expect(warning()).toBeNull()
    expect(forecastCalls().length - asked).toBe(3)
  })

  it('switches the trip with one tap, and follows the new carpark', async () => {
    world = { BE3: { lots: 8, forecast: 3 }, BE4: { lots: 120, distance: 220, forecast: 100 } }
    await go()
    fireEvent.click(screen.getByRole('link', { name: 'Switch to Blk BE4 and get directions' }))
    await tick(0)
    expect(panel()?.textContent).toContain('Blk BE4')
    expect(warning()).toBeNull()
    expect(outlook()).toBe('good')
    expect(forecastCalls().at(-1)?.searchParams.getAll('carpark')).toEqual(['BE4'])
    expect(JSON.parse(localStorage.getItem(TRIP_KEY) ?? 'null')?.carpark.id).toBe('BE4')
  })

  it('ends on End, and stops checking', async () => {
    await go()
    fireEvent.click(screen.getByRole('button', { name: 'End trip to Blk 187 Bishan St 13' }))
    expect(panel()).toBeNull()
    expect(localStorage.getItem(TRIP_KEY)).toBeNull()
    const before = calls.length
    await tick(5 * MIN)
    expect(calls.length).toBe(before)
  })

  it('ends itself 15 minutes after the expected arrival', async () => {
    await go()
    await tick(24 * MIN)
    expect(panel()).not.toBeNull()
    // Past the arrival time: the forecast is spent, so just the live count.
    expect(panel()?.textContent).toContain('Trip ends 5.25pm')
    expect(outlook()).toBe('none')
    await tick(MIN)
    expect(panel()).toBeNull()
    expect(localStorage.getItem(TRIP_KEY)).toBeNull()
  })

  it('survives a reload, and checks again at once', async () => {
    const { unmount } = await go()
    await tick(2 * MIN)
    // The page goes away: nothing of the first app is left running.
    unmount()
    expect(panel()).toBeNull()
    await tick(5 * MIN)
    const before = carparkCalls().length
    world.BE3 = { lots: 77, forecast: 60 }
    render(<Harness />)
    expect(panel()?.textContent).toContain('Blk 187 Bishan St 13')
    await tick(0)
    expect(carparkCalls().length).toBe(before + 1)
    expect(count()).toContain('077')
  })

  it('rests while the page is hidden (out in Maps) and checks on coming back', async () => {
    await go()
    visibility = 'hidden'
    const before = carparkCalls().length
    await tick(3 * MIN)
    expect(carparkCalls().length).toBe(before)
    visibility = 'visible'
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(carparkCalls().length).toBe(before + 1)
  })

  it('with no forecast shows the live count only, and never warns', async () => {
    world = { BE3: { lots: 1 }, BE4: { lots: 120, distance: 220 } }
    await go()
    await tick(MIN)
    expect(count()).toContain('001')
    expect(outlook()).toBe('none')
    expect(panel()?.querySelector('[data-trip-outlook]')).toBeNull()
    expect(panel()?.textContent).not.toContain('FORECAST')
    expect(warning()).toBeNull()
  })
})
