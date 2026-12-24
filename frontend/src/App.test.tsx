import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { filterControl } from '@/test/filterControl'
import type { LatLon } from './types'

// The lazy map and geolocation are irrelevant to these list-state assertions.
const { MapMock } = vi.hoisted(() => ({ MapMock: vi.fn(() => null) }))
vi.mock('./Map', () => ({ default: MapMock }))
vi.mock('./geo', () => ({ getCurrentPosition: vi.fn(() => Promise.reject(new Error('no geo'))) }))

import App from './App'

const okJson = (data: unknown, headerValues: Record<string, string> = {}) => ({
  ok: true,
  status: 200,
  headers: new Headers(headerValues),
  json: async () => data,
})

const liveHeaders = (freshUntil: number) => ({
  'X-EhParkLeh-Availability-State': 'hit',
  'X-EhParkLeh-Availability-Fresh-Until': new Date(freshUntil).toISOString(),
  'X-EhParkLeh-Ev-State': 'disabled',
})

// The list eyebrow splits its count into a <span>, so a plain text match never
// sees the whole sentence; match on normalised element text instead. The
// eyebrow is uppercased in CSS, so its text is still sentence-case here, and it
// names the sort in force rather than assuming "nearest".
const spotsNearby = (n: number, order = 'best bet first') =>
  screen.getByText(
    (_, node) =>
      (node?.textContent ?? '').replace(/\s+/g, ' ').trim() ===
      `${n} spot${n === 1 ? '' : 's'} · ${order}`,
  )

// The freshness tag under each card's count (LIVE, RECENT, SAVED, NO DATA).
const ledTags = () =>
  Array.from(document.querySelectorAll('[data-led-tag]')).map((el) => el.textContent)

const lastMapProps = () =>
  (MapMock.mock.calls as unknown[][]).at(-1)?.[0] as { osmParking: unknown[] } | undefined

// Make the app see a phone: the mobile width query matches, nothing else does.
const stubPhone = () => {
  const matchMedia = vi.fn(
    (query: string) =>
      ({
        matches: query === '(max-width: 767.98px)',
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }) as unknown as MediaQueryList,
  )
  vi.stubGlobal('matchMedia', matchMedia)
  return matchMedia
}

const carpark = (id: string, address = id) => ({
  id,
  name: null,
  address,
  lat: 1.37,
  lon: 103.85,
  distance_m: 100,
  lots_available: 10,
  total_lots: 20,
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

// Coordinates default far from `carpark()`'s (1.37, 103.85) so an OSM entry
// isn't accidentally deduped in tests that don't care about that; override
// lat/lon to co-locate one deliberately.
const osm = (id: string, name = id) => ({
  id,
  name,
  lat: 1.3,
  lon: 103.8,
  distance_m: 120,
  source: 'osm',
  fee: null,
  parking_type: null,
  capacity: null,
})

beforeEach(() => {
  localStorage.clear()
  MapMock.mockClear()
  // A ?lat/lon URL makes App run one search on mount, so we can assert its result state.
  window.history.replaceState(null, '', '/?lat=1.37&lon=103.85')
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('App search result states', () => {
  it('does not duplicate the initial deep-link search after the filter debounce', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => okJson([]))
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/carparks'))).toHaveLength(1)
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/parking/osm'))).toHaveLength(1)
    vi.useRealTimers()
  })

  it('publishes primary carpark results without waiting for optional OSM', async () => {
    let resolveOsm: ((response: ReturnType<typeof okJson>) => void) | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (String(input).includes('/api/parking/osm')) {
        return new Promise((resolve) => { resolveOsm = resolve })
      }
      return Promise.resolve(okJson([carpark('primary-result', 'Primary result')]))
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    expect(await screen.findByText('Primary result')).toBeInTheDocument()
    expect(screen.queryByText(/Finding spots/i)).not.toBeInTheDocument()
    await act(async () => { resolveOsm?.(okJson([])) })
  })

  it('keeps primary results when the optional OSM request fails', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (String(input).includes('/api/parking/osm')) {
        return Promise.resolve({ ok: false, status: 503, json: async () => ({}) })
      }
      return Promise.resolve(okJson([carpark('fallback-result', 'Fallback result')]))
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    expect(await screen.findByText('Fallback result')).toBeInTheDocument()
    expect(screen.queryByText(/Can't reach the server/i)).not.toBeInTheDocument()
    expect(await screen.findByText(/Some map parking spots could not be loaded/i)).toBeInTheDocument()
  })

  it('serves a stale OSM fallback as normal data, without the unavailable strip', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (String(input).includes('/api/parking/osm')) {
        return Promise.resolve(okJson([], { 'X-EhParkLeh-Osm-State': 'stale' }))
      }
      return Promise.resolve(okJson([carpark('stale-fallback-result', 'Stale fallback result')]))
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    expect(await screen.findByText('Stale fallback result')).toBeInTheDocument()
    expect(screen.queryByText(/Can't reach the server/i)).not.toBeInTheDocument()
    // A stale cached snapshot is still real map data: no failure strip.
    await act(async () => {
      await Promise.resolve()
    })
    expect(screen.queryByText(/Some map parking spots could not be loaded/i)).not.toBeInTheDocument()
  })

  it('bounds an optional OSM timeout without blocking or removing primary results', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes('/api/parking/osm')) {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('timed out', 'AbortError')))
        })
      }
      return Promise.resolve(okJson([carpark('timeout-result', 'Timeout result')]))
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)
    await act(async () => {
      await Promise.resolve()
    })
    expect(screen.getByText('Timeout result')).toBeInTheDocument()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000)
    })
    expect(screen.getByText('Timeout result')).toBeInTheDocument()
    expect(screen.queryByText(/Can't reach the server/i)).not.toBeInTheDocument()
    expect(screen.getByText(/Some map parking spots could not be loaded/i)).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('keeps saved results visible and labelled during a slow live refresh', async () => {
    window.history.replaceState(null, '', '/')
    localStorage.setItem(
      'ehparkleh:last',
      JSON.stringify({
        carparks: [carpark('saved-result', 'Saved result')],
        osmParking: [],
        center: { lat: 1.37, lon: 103.85 },
        ts: 0,
      }),
    )
    let resolvePrimary: ((response: ReturnType<typeof okJson>) => void) | undefined
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? new Promise((resolve) => { resolvePrimary = resolve })
          : Promise.resolve(okJson([])),
      ),
    )

    render(<App />)

    expect(await screen.findByText('Saved result')).toBeInTheDocument()
    expect(screen.getByText('Saved')).toBeInTheDocument()
    expect(screen.getByText(/Refreshing saved spots/i)).toBeInTheDocument()
    await act(async () => { resolvePrimary?.(okJson([carpark('fresh-result', 'Fresh result')])) })
  })

  it('downgrades live results when the feed snapshot deadline passes', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-08-09T11:00:00.000Z'))
    const freshUntil = Date.now() + 1_000
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? Promise.resolve(okJson([carpark('aging-result', 'Aging result')], liveHeaders(freshUntil)))
          : Promise.resolve(okJson([])),
      ),
    )

    render(<App />)
    await act(async () => { await Promise.resolve() })
    expect(ledTags()).toEqual(['LIVE'])

    await act(async () => { await vi.advanceTimersByTimeAsync(1_001) })
    expect(ledTags()).toEqual(['RECENT'])
    // The notice lives on the count, as on the phone: no band across the rail.
    expect(screen.queryByText(/Lot counts are from a recent update/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/refresh runs/i)).not.toBeInTheDocument()

    await act(async () => { await vi.advanceTimersByTimeAsync(120_000) })
    expect(ledTags()).toEqual(['SAVED'])
  })

  it('labels retained live results saved when the browser goes offline', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? Promise.resolve(okJson([carpark('offline-result', 'Offline result')], liveHeaders(Date.now() + 60_000)))
          : Promise.resolve(okJson([])),
      ),
    )

    render(<App />)
    expect(await screen.findByText('Offline result')).toBeInTheDocument()
    expect(ledTags()).toEqual(['LIVE'])

    act(() => window.dispatchEvent(new Event('offline')))
    expect(ledTags()).toEqual(['SAVED'])
  })

  it('labels previous live results saved when a later search errors', async () => {
    let primaryCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        if (!String(input).includes('/api/carparks')) return Promise.resolve(okJson([]))
        primaryCalls += 1
        return Promise.resolve(
          primaryCalls === 1
            ? okJson([carpark('retained-result', 'Retained result')], liveHeaders(Date.now() + 60_000))
            : { ok: false, status: 503, headers: new Headers(), json: async () => ({}) },
        )
      }),
    )

    render(<App />)
    expect(await screen.findByText('Retained result')).toBeInTheDocument()
    expect(ledTags()).toEqual(['LIVE'])

    fireEvent.click(filterControl('button', /EV charging/i))
    expect(await screen.findByText(/Can't reach the server/i)).toBeInTheDocument()
    expect(screen.getByText('Retained result')).toBeInTheDocument()
    expect(ledTags()).toEqual(['SAVED'])
  })

  it('uses causal-neutral copy for a slow primary request', async () => {
    vi.useFakeTimers()
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? new Promise(() => {})
          : Promise.resolve(okJson([])),
      ),
    )

    render(<App />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000)
    })

    expect(screen.getByText(/Live parking data is taking longer than usual/i)).toBeInTheDocument()
    expect(screen.queryByText(/Waking the server/i)).not.toBeInTheDocument()
    vi.useRealTimers()
  })

  it('shows a neutral empty state (not an error) when a search returns nothing', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => okJson([])),
    )
    render(<App />)
    expect(await screen.findByText(/No public carpark here leh/i)).toBeInTheDocument()
    expect(screen.queryByText(/Can't reach the server/i)).not.toBeInTheDocument()
  })

  it('heads the rail with logo A, kept decorative so the app name is announced once', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => okJson([])),
    )
    const { container } = render(<App />)
    await act(async () => {})

    // The rail's <h1> carries the name once, as text; the drawn lockup (the
    // green P tile and the wordmark) is decorative, or a screen reader would
    // say "EhParkLeh" twice on every page load.
    const heading = screen.getByRole('heading', { level: 1, name: 'EhParkLeh' })
    const lockup = heading.querySelector('[data-brand-lockup]')
    expect(lockup).toHaveAttribute('aria-hidden', 'true')
    expect(lockup?.textContent).toBe('EhParkLeh')
    expect(lockup?.querySelector('svg')?.getAttribute('viewBox')).toBe('0 0 64 64')
    expect(screen.queryByRole('img', { name: /EhParkLeh/i })).not.toBeInTheDocument()
    // The old gantry board, its E·P·L tiles and its tagline are gone.
    expect(screen.queryByText('GOT LOT ANOT ??')).not.toBeInTheDocument()
    expect(container.querySelector('svg[viewBox="0 0 56 26"]')).toBeNull()
  })

  it('announces the list count as a plain sentence, not the shouted board eyebrow', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson([carpark('cp-1', 'Carpark 1')])
          : okJson([]),
      ),
    )
    render(<App />)

    // The eyebrow is uppercased in CSS, and Chrome carries text-transform into
    // the accessibility tree, so the announced sentence has to be its own node.
    const live = await screen.findByText(/1 spot nearby, sorted by best bet first/i)
    expect(live).toHaveAttribute('aria-live', 'polite')
    // ...and the decorative eyebrow must stay out of the tree, or the count is
    // announced twice.
    expect(spotsNearby(1)).toHaveAttribute('aria-hidden', 'true')
  })

  it('widens the search to the largest radius when the empty state offers the nearest', async () => {
    const fetchMock = vi.fn(async () => okJson([]))
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    // The default 500m search found nothing, so the offer is on screen.
    expect(await screen.findByText(/Nothing public within 500 m/i)).toBeInTheDocument()
    fetchMock.mockClear()

    fireEvent.click(screen.getByRole('button', { name: /Show nearest/i }))

    // It widens to the selector's largest radius and says so in the copy...
    expect(await screen.findByText(/Nothing public within 2 km/i)).toBeInTheDocument()
    await vi.waitFor(() =>
      expect(
        (fetchMock.mock.calls as unknown[][]).some((c) => String(c[0]).includes('radius=2000')),
      ).toBe(true),
    )
    // ...and stops offering, because there is nothing wider left to reach for.
    expect(screen.queryByRole('button', { name: /Show nearest/i })).not.toBeInTheDocument()
  })

  it('shows an error banner (not the empty state) when the carparks request fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).includes('/api/carparks')) return { ok: false, status: 500, json: async () => ({}) }
        return okJson([])
      }),
    )
    render(<App />)
    expect(await screen.findByText(/Can't reach the server/i)).toBeInTheDocument()
    expect(screen.queryByText(/No public carpark here leh/i)).not.toBeInTheDocument()
  })

  it('keeps a submitted no-match distinct from an address-service failure', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/geocode')
          ? { ok: false, status: 404, json: async () => ({}) }
          : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText(/No public carpark here leh/i)

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Not a real address' } })
    fireEvent.submit(screen.getByRole('search'))

    expect(await screen.findByText(/Couldn't find that place/i)).toBeInTheDocument()
    expect(screen.queryByText(/Can't reach the server/i)).not.toBeInTheDocument()
  })

  it('reports a submitted address-service failure instead of a no-match', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/geocode')
          ? { ok: false, status: 502, json: async () => ({}) }
          : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText(/No public carpark here leh/i)

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Toa Payoh' } })
    fireEvent.submit(screen.getByRole('search'))

    expect(await screen.findByText(/Can't reach the server/i)).toBeInTheDocument()
    expect(screen.queryByText(/Couldn't find that place/i)).not.toBeInTheDocument()
  })

  it('says place search is down, and to use Near me, when the backend has it switched off', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/geocode')
          ? { ok: false, status: 503, json: async () => ({ detail: 'Place search is temporarily unavailable' }) }
          : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText(/No public carpark here leh/i)

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'ION Orchard' } })
    fireEvent.submit(screen.getByRole('search'))

    expect(await screen.findByText('Place search is down right now. Try Near me or a recent search.')).toBeInTheDocument()
    expect(screen.queryByText(/Can't reach the server/i)).not.toBeInTheDocument()
  })

  it('only obtains location after the person chooses Near me', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => okJson([])))
    const { getCurrentPosition } = await import('./geo')
    render(<App />)

    expect(getCurrentPosition).not.toHaveBeenCalled()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /near me/i }))
    })
    expect(getCurrentPosition).toHaveBeenCalledOnce()
  })

  it('keeps the browser-settings recovery when Near me is denied', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => okJson([])))
    const { getCurrentPosition } = await import('./geo')
    vi.mocked(getCurrentPosition).mockRejectedValueOnce({ code: 1 })
    render(<App />)

    fireEvent.click(screen.getByRole('button', { name: /near me/i }))
    expect(await screen.findByText(/Location is blocked for this site/i)).toBeInTheDocument()
  })

  it('keeps the lazy map out of a phone that has not searched yet', async () => {
    const matchMedia = stubPhone()
    window.history.replaceState(null, '', '/')
    vi.stubGlobal('fetch', vi.fn(async () => okJson([])))

    render(<App />)

    expect(await screen.findByText('Where to, boss?')).toBeInTheDocument()
    expect(matchMedia).toHaveBeenCalledWith('(max-width: 767.98px)')
    expect(MapMock).not.toHaveBeenCalled()
  })

  it('does not refetch OSM when a non-spatial filter changes', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => okJson([]))
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    await act(async () => {})
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/parking/osm'))).toHaveLength(1)

    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/carparks'))).toHaveLength(2)
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/parking/osm'))).toHaveLength(1)
    vi.useRealTimers()
  })

  it('retries OSM when a filter aborts the still-pending optional request', async () => {
    vi.useFakeTimers()
    let osmCalls = 0
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).includes('/api/parking/osm')) return Promise.resolve(okJson([]))
      osmCalls += 1
      if (osmCalls > 1) return Promise.resolve(okJson([]))
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('superseded', 'AbortError')))
      })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    await act(async () => {})
    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(osmCalls).toBe(2)
    vi.useRealTimers()
  })

  it('does not refetch OSM when a debounced radius change returns to the radius already searched', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => okJson([]))
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    await act(async () => {})
    fireEvent.click(filterControl('radio', '1km'))
    fireEvent.click(filterControl('radio', '500m'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/carparks'))).toHaveLength(2)
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/parking/osm'))).toHaveLength(1)
    vi.useRealTimers()
  })

  it('does not publish an old filter response during the next debounce', async () => {
    vi.useFakeTimers()
    let resolveOldFilter: ((response: ReturnType<typeof okJson>) => void) | undefined
    let carparkCalls = 0
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (!String(input).includes('/api/carparks')) return Promise.resolve(okJson([]))
      carparkCalls += 1
      if (carparkCalls === 1) return Promise.resolve(okJson([carpark('initial-result', 'Initial result')]))
      return new Promise((resolve) => { resolveOldFilter = resolve })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})
    expect(screen.getByText('Initial result')).toBeInTheDocument()

    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => { await vi.advanceTimersByTimeAsync(250) })
    fireEvent.click(filterControl('button', /Car wash/i))
    await act(async () => {
      resolveOldFilter?.(okJson([carpark('old-result', 'Old result')]))
      await Promise.resolve()
    })

    expect(screen.queryByText('Old result')).not.toBeInTheDocument()
    expect(screen.getByText(/Finding spots/i)).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('keeps a pending location search when its filters change', async () => {
    vi.useFakeTimers()
    let carparkCalls = 0
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (!String(input).includes('/api/carparks')) return Promise.resolve(okJson([]))
      carparkCalls += 1
      if (carparkCalls === 1) return new Promise(() => {})
      return Promise.resolve(okJson([carpark('filtered-result', 'Filtered result')]))
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    await act(async () => {})

    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => { await vi.advanceTimersByTimeAsync(250) })

    const carparkRequests = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/carparks'))
    expect(carparkRequests).toHaveLength(2)
    expect(String(carparkRequests[1][0])).toContain('lat=1.37')
    expect(String(carparkRequests[1][0])).toContain('has_ev=true')
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/parking/osm'))).toHaveLength(2)
    expect(screen.getByText('Filtered result')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('keeps new-location state when a filter retries the search', async () => {
    vi.useFakeTimers()
    localStorage.setItem(
      'ehparkleh:recent',
      JSON.stringify([{ query: 'Pending place', lat: 1.4, lon: 103.9, ts: 0 }]),
    )
    let destinationCalls = 0
    let resolveRetriedDestination: ((response: ReturnType<typeof okJson>) => void) | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (!url.includes('/api/carparks')) return Promise.resolve(okJson([]))
      if (url.includes('lat=1.37')) return Promise.resolve(okJson([carpark('current-result', 'Current result')]))
      destinationCalls += 1
      if (destinationCalls === 1) return new Promise(() => {})
      return new Promise((resolve) => { resolveRetriedDestination = resolve })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})
    expect(screen.getByText('Current result')).toBeInTheDocument()

    fireEvent.focus(screen.getByRole('combobox', { name: /search a destination/i }))
    // The focused-search row now names the place and says when it was last
    // searched, so the accessible name carries both.
    fireEvent.mouseDown(screen.getByRole('button', { name: /^Pending place/ }))
    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => { await vi.advanceTimersByTimeAsync(250) })
    await act(async () => {
      resolveRetriedDestination?.(okJson([carpark('destination-result', 'Destination result')]))
      await Promise.resolve()
    })

    expect(screen.getByText('Destination result')).toBeInTheDocument()
    expect(window.location.search).toContain('lat=1.40000')
    expect(JSON.parse(localStorage.getItem('ehparkleh:last') || '{}').center).toEqual({ lat: 1.4, lon: 103.9 })
    vi.useRealTimers()
  })

  it('uses current filters after delayed geocoding', async () => {
    vi.useFakeTimers()
    let resolveGeocode: ((response: ReturnType<typeof okJson>) => void) | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/geocode')) return new Promise((resolve) => { resolveGeocode = resolve })
      if (!url.includes('/api/carparks')) return Promise.resolve(okJson([]))
      if (url.includes('lat=1.37')) return Promise.resolve(okJson([carpark('current-result', 'Current result')]))
      return Promise.resolve(okJson([carpark('geocoded-result', 'Geocoded result')]))
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})
    expect(screen.getByText('Current result')).toBeInTheDocument()

    const searchBox = screen.getByRole('combobox', { name: /search a destination/i })
    fireEvent.change(searchBox, { target: { value: 'Geocoded place' } })
    fireEvent.submit(searchBox.closest('form')!)
    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      resolveGeocode?.(okJson({ lat: 1.4, lon: 103.9 }))
      await Promise.resolve()
    })

    const destinationRequest = fetchMock.mock.calls.find(([url]) =>
      String(url).includes('/api/carparks') && String(url).includes('lat=1.4'),
    )
    expect(String(destinationRequest?.[0])).toContain('has_ev=true')
    expect(screen.getByText('Geocoded result')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('uses current filters after delayed location lookup', async () => {
    vi.useFakeTimers()
    let resolveLocation: ((location: LatLon) => void) | undefined
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (!url.includes('/api/carparks')) return Promise.resolve(okJson([]))
      if (url.includes('lat=1.37')) return Promise.resolve(okJson([carpark('current-result', 'Current result')]))
      return Promise.resolve(okJson([carpark('nearby-result', 'Nearby result')]))
    })
    vi.stubGlobal('fetch', fetchMock)
    const { getCurrentPosition } = await import('./geo')
    vi.mocked(getCurrentPosition).mockImplementationOnce(
      () => new Promise<LatLon>((resolve) => { resolveLocation = resolve }),
    )
    render(<App />)
    await act(async () => {})
    expect(screen.getByText('Current result')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /near me/i }))
    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      resolveLocation?.({ lat: 1.4, lon: 103.9 })
      await Promise.resolve()
    })

    const destinationRequest = fetchMock.mock.calls.find(([url]) =>
      String(url).includes('/api/carparks') && String(url).includes('lat=1.4'),
    )
    expect(String(destinationRequest?.[0])).toContain('has_ev=true')
    expect(screen.getByText('Nearby result')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('ignores an older filter response after a newer request starts', async () => {
    vi.useFakeTimers()
    let resolveFirstFilter: ((response: ReturnType<typeof okJson>) => void) | undefined
    let resolveSecondFilter: ((response: ReturnType<typeof okJson>) => void) | undefined
    let carparkCalls = 0
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      if (!String(input).includes('/api/carparks')) return Promise.resolve(okJson([]))
      carparkCalls += 1
      if (carparkCalls === 1) return Promise.resolve(okJson([]))
      if (carparkCalls === 2) return new Promise((resolve) => { resolveFirstFilter = resolve })
      return new Promise((resolve) => { resolveSecondFilter = resolve })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})

    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => { await vi.advanceTimersByTimeAsync(250) })
    fireEvent.click(filterControl('button', /Car wash/i))
    await act(async () => { await vi.advanceTimersByTimeAsync(250) })

    await act(async () => {
      resolveSecondFilter?.(okJson([carpark('new-result', 'New result')]))
      await Promise.resolve()
    })
    expect(screen.getByText('New result')).toBeInTheDocument()
    await act(async () => { resolveFirstFilter?.(okJson([carpark('old-result', 'Old result')])) })

    expect(screen.getByText('New result')).toBeInTheDocument()
    expect(screen.queryByText('Old result')).not.toBeInTheDocument()
    vi.useRealTimers()
  })
})

describe('OSM layer under active filters', () => {
  // OSM has no amenity/category data, so it can never genuinely match a
  // filter. It also isn't refetched on a filter toggle (only carparks are),
  // so these tests reuse the same OSM response across both fetches.
  it('hides OSM entries, and drops them from the count, once a filter narrows the carpark set', async () => {
    vi.useFakeTimers()
    let carparkCalls = 0
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/parking/osm')) return Promise.resolve(okJson([osm('osm-1', 'Open lot')]))
      if (!url.includes('/api/carparks')) return Promise.resolve(okJson([]))
      carparkCalls += 1
      return Promise.resolve(
        okJson(
          carparkCalls === 1
            ? [carpark('cp-1', 'Carpark 1'), carpark('cp-2', 'Carpark 2')]
            : [carpark('cp-1', 'Carpark 1')],
        ),
      )
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})

    expect(screen.getByText('Open lot')).toBeInTheDocument()
    expect(spotsNearby(3)).toBeInTheDocument()
    expect(lastMapProps()?.osmParking).toEqual([expect.objectContaining({ id: 'osm-1' })])

    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(screen.queryByText('Open lot')).not.toBeInTheDocument()
    expect(spotsNearby(1)).toBeInTheDocument()
    expect(lastMapProps()?.osmParking).toEqual([])
    vi.useRealTimers()
  })

  it('restores OSM entries to the list and the count once the filter chip is switched off', async () => {
    vi.useFakeTimers()
    // Car wash, like EV charging, is a server-side amenity filter with no OSM
    // counterpart: the same OSM response is reused across all three fetches
    // because a non-spatial filter change never refetches OSM.
    let carparkCalls = 0
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/parking/osm')) return Promise.resolve(okJson([osm('osm-1', 'Open lot')]))
      if (!url.includes('/api/carparks')) return Promise.resolve(okJson([]))
      carparkCalls += 1
      return Promise.resolve(
        okJson(
          carparkCalls === 2
            ? [carpark('cp-1', 'Carpark 1')]
            : [carpark('cp-1', 'Carpark 1'), carpark('cp-2', 'Carpark 2')],
        ),
      )
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})

    expect(screen.getByText('Open lot')).toBeInTheDocument()
    expect(spotsNearby(3)).toBeInTheDocument()

    fireEvent.click(filterControl('button', /Car wash/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(screen.queryByText('Open lot')).not.toBeInTheDocument()
    expect(spotsNearby(1)).toBeInTheDocument()
    expect(lastMapProps()?.osmParking).toEqual([])

    fireEvent.click(filterControl('button', /Car wash/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    expect(screen.getByText('Open lot')).toBeInTheDocument()
    expect(spotsNearby(3)).toBeInTheDocument()
    expect(lastMapProps()?.osmParking).toEqual([expect.objectContaining({ id: 'osm-1' })])
    // The OSM layer came back from state, not a second network round trip.
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/parking/osm'))).toHaveLength(1)
    vi.useRealTimers()
  })

  it('never resurfaces an OSM pin that a looser search had suppressed, once a filter removes the carpark sitting on it', async () => {
    vi.useFakeTimers()
    let carparkCalls = 0
    const evCarpark = { ...carpark('cp-ev', 'EV carpark'), ev: true, lat: 1.4, lon: 103.9 }
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      // Sits on top of the non-EV carpark below (same coordinates), so the
      // unfiltered dedupe suppresses it from the start.
      if (url.includes('/api/parking/osm')) {
        return Promise.resolve(okJson([{ ...osm('osm-1', 'Suppressed lot'), lat: 1.37, lon: 103.85 }]))
      }
      if (!url.includes('/api/carparks')) return Promise.resolve(okJson([]))
      carparkCalls += 1
      return Promise.resolve(
        okJson(carparkCalls === 1 ? [carpark('cp-non-ev', 'Non-EV carpark'), evCarpark] : [evCarpark]),
      )
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await act(async () => {})

    // Baseline: the OSM pin sits on the non-EV carpark, so dedupe hides it.
    expect(screen.queryByText('Suppressed lot')).not.toBeInTheDocument()
    expect(spotsNearby(2)).toBeInTheDocument()
    expect(lastMapProps()?.osmParking).toEqual([])

    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })

    // The EV filter drops the non-EV carpark the OSM pin was hiding behind.
    // It must stay suppressed, not reappear as an unlabelled "matching" entry.
    expect(screen.queryByText('Suppressed lot')).not.toBeInTheDocument()
    expect(spotsNearby(1)).toBeInTheDocument()
    expect(lastMapProps()?.osmParking).toEqual([])
    vi.useRealTimers()
  })
})

describe('App splash', () => {
  it('holds the gantry board over the app while the first search runs', async () => {
    vi.useFakeTimers()
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? new Promise(() => {})
          : Promise.resolve(okJson([])),
      ),
    )

    render(<App />)
    await act(async () => {})

    expect(screen.getByText('checking lots…')).toBeInTheDocument()

    // ...and hands off to the list's own loading copy rather than sitting on
    // top of a genuinely slow request.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_500)
    })
    expect(screen.queryByText('checking lots…')).not.toBeInTheDocument()
    vi.useRealTimers()
  })

  it('comes down as soon as the first results land', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks') ? okJson([carpark('cp-1', 'Carpark 1')]) : okJson([]),
      ),
    )

    render(<App />)
    expect(await screen.findByText('Carpark 1')).toBeInTheDocument()
    await vi.waitFor(() =>
      expect(screen.queryByText('checking lots…')).not.toBeInTheDocument(),
    )
  })
})

describe('App filter status eyebrow', () => {
  it('names every active filter and clears them from the same line', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks') ? okJson([carpark('cp-1', 'Carpark 1')]) : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText('Carpark 1')

    // Nothing filtered: no eyebrow at all.
    expect(screen.queryByText(/^Showing .* only$/)).not.toBeInTheDocument()

    fireEvent.click(filterControl('button', /EV charging/i))
    expect(await screen.findByText('Showing EV charging only')).toBeInTheDocument()

    fireEvent.click(filterControl('button', /Car wash/i))
    expect(await screen.findByText('Showing EV charging + car wash only')).toBeInTheDocument()

    // The rail's own Clear, on the line that names the filters (the open
    // Filters dialog has one of its own).
    const line = screen.getByText('Showing EV charging + car wash only').parentElement as HTMLElement
    fireEvent.click(within(line).getByRole('button', { name: /^Clear/ }))
    await vi.waitFor(() =>
      expect(screen.queryByText(/^Showing .* only$/)).not.toBeInTheDocument(),
    )
  })
})

describe('App offline board', () => {
  const liveCarpark = (id: string, address: string, lots: number) => ({
    ...carpark(id, address),
    lots_available: lots,
  })

  it('says it cannot get signal, and tildes every count it can no longer vouch for', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson([liveCarpark('cp-1', 'Blk 678A CCK Crescent', 60)], liveHeaders(Date.now() + 60_000))
          : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText('Blk 678A CCK Crescent')
    // Online, the count is written as a live board reads it.
    expect(screen.getByText('060')).toBeInTheDocument()

    act(() => window.dispatchEvent(new Event('offline')))

    expect(screen.getByText('hais…cannot get signal lah')).toBeInTheDocument()
    expect(screen.getByText('~060')).toBeInTheDocument()
    expect(screen.queryByText('060')).not.toBeInTheDocument()
    expect(
      screen.getByText('Stale counts always say so — we never show an old number as live.'),
    ).toBeInTheDocument()
    // The thin offline strip stands down: the board is now saying it properly.
    expect(screen.queryByText(/You're offline/i)).not.toBeInTheDocument()
  })

  it('retries the same place from Try again', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) =>
      String(input).includes('/api/carparks')
        ? okJson([liveCarpark('cp-1', 'Blk 678A CCK Crescent', 60)], liveHeaders(Date.now() + 60_000))
        : okJson([]),
    )
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await screen.findByText('Blk 678A CCK Crescent')

    act(() => window.dispatchEvent(new Event('offline')))
    const before = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/carparks')).length

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/carparks')).length,
      ).toBe(before + 1),
    )
  })
})

describe('App last-session snapshot', () => {
  // The snapshot a filtered session writes: an EV-filtered carpark subset,
  // the OSM pins that session had hidden, and the filters that produced it.
  const evCarpark = () => ({
    ...carpark('cp-ev', 'EV carpark'),
    ev: true,
    ev_total: 2,
    ev_available: 1,
  })
  const plainCarpark = () => carpark('cp-plain', 'Plain carpark')
  const filteredSnapshot = () => ({
    carparks: [evCarpark()],
    osmParking: [osm('osm-1', 'Open lot')],
    center: { lat: 1.37, lon: 103.85 },
    ts: 0,
    filters: {
      radius: 500,
      category: null,
      freeSunPh: false,
      hasLots: false,
      hasEv: true,
      hasCarwash: false,
    },
  })

  const goOffline = () =>
    Object.defineProperty(window.navigator, 'onLine', { value: false, configurable: true })
  const goOnline = () =>
    Object.defineProperty(window.navigator, 'onLine', { value: true, configurable: true })

  it('offline cold open restores a filtered snapshot with its chips on, not as the whole picture', async () => {
    window.history.replaceState(null, '', '/')
    localStorage.setItem('ehparkleh:last', JSON.stringify(filteredSnapshot()))
    goOffline()
    const fetchMock = vi.fn(async () => {
      throw new TypeError('Failed to fetch')
    })
    vi.stubGlobal('fetch', fetchMock)

    try {
      render(<App />)

      expect(await screen.findByText('EV carpark')).toBeInTheDocument()
      expect(screen.queryByText('Plain carpark')).not.toBeInTheDocument()
      // The filter state is restored with the rows, so the board says what it
      // is instead of passing the subset off as everything nearby.
      expect(screen.getByText(/Showing EV charging only/i)).toBeInTheDocument()
      expect(filterControl('button', /EV charging/i)).toHaveAttribute(
        'aria-pressed',
        'true',
      )
      // The OSM pins the filtered view deliberately hid stay hidden...
      expect(lastMapProps()?.osmParking).toEqual([])
      // ...so the count matches what a real EV search produced.
      expect(spotsNearby(1)).toBeInTheDocument()
      // Time staleness is still labelled as before.
      expect(screen.getByText('Saved')).toBeInTheDocument()
      // Offline restore never touches the network.
      expect(fetchMock).not.toHaveBeenCalled()
    } finally {
      goOnline()
    }
  })

  it('online cold open refreshes with the restored filters, not a silent unfiltered swap', async () => {
    window.history.replaceState(null, '', '/')
    localStorage.setItem('ehparkleh:last', JSON.stringify(filteredSnapshot()))
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/parking/osm')) return okJson([osm('osm-1', 'Open lot')])
      if (url.includes('/api/carparks')) {
        return url.includes('has_ev=true') ? okJson([evCarpark()]) : okJson([evCarpark(), plainCarpark()])
      }
      return okJson([])
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // Exactly one primary request, carrying the restored filter and radius.
    await vi.waitFor(() =>
      expect(fetchMock.mock.calls.filter(([u]) => String(u).includes('/api/carparks'))).toHaveLength(1),
    )
    const refreshUrl = String(
      fetchMock.mock.calls.find(([u]) => String(u).includes('/api/carparks'))?.[0],
    )
    expect(refreshUrl).toContain('has_ev=true')
    expect(refreshUrl).toContain('radius=500')

    // And the filter UI survives the refreshed result set.
    expect(await screen.findByText('EV carpark')).toBeInTheDocument()
    expect(screen.getByText(/Showing EV charging only/i)).toBeInTheDocument()
    expect(filterControl('button', /EV charging/i)).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(lastMapProps()?.osmParking).toEqual([])
  })

  it('records the active filters in the snapshot when a filtered search moves to a new place', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/geocode')) return okJson({ lat: 1.4, lon: 103.9, address: 'Bishan' })
      if (url.includes('/api/suggestions')) return okJson([])
      if (url.includes('/api/parking/osm')) return okJson([osm('osm-1', 'Open lot')])
      if (url.includes('/api/carparks')) {
        return url.includes('has_ev=true') ? okJson([evCarpark()]) : okJson([evCarpark(), plainCarpark()])
      }
      throw new Error(`unexpected fetch ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })
    fireEvent.click(filterControl('button', /EV charging/i))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })

    // New place while the chip is on: the stored subset must carry its filters.
    const box = screen.getAllByRole('combobox')[0]
    fireEvent.change(box, { target: { value: 'Bishan' } })
    fireEvent.submit(box.closest('form')!)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })

    const snap = JSON.parse(localStorage.getItem('ehparkleh:last') || 'null')
    expect(snap.center).toEqual({ lat: 1.4, lon: 103.9 })
    expect(snap.carparks.map((c: { id: string }) => c.id)).toEqual(['cp-ev'])
    expect(snap.filters).toEqual({
      radius: 500,
      category: null,
      freeSunPh: false,
      hasLots: false,
      hasEv: true,
      hasCarwash: false,
    })
    vi.useRealTimers()
  })

  it('deep-link opens ignore stored snapshot filters entirely', async () => {
    // beforeEach already points the URL at /?lat=&lon=, so this open is a
    // reproducible shared link even though storage holds a filtered snapshot.
    localStorage.setItem('ehparkleh:last', JSON.stringify(filteredSnapshot()))
    const fetchMock = vi.fn(async (input: RequestInfo | URL) =>
      String(input).includes('/api/parking/osm')
        ? okJson([])
        : okJson([evCarpark(), plainCarpark()]),
    )
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    expect(await screen.findByText('Plain carpark')).toBeInTheDocument()
    const carparkUrl = String(
      fetchMock.mock.calls.find(([u]) => String(u).includes('/api/carparks'))?.[0],
    )
    expect(carparkUrl).not.toContain('has_ev')
    expect(screen.queryByText(/^Showing .* only$/)).not.toBeInTheDocument()
    expect(filterControl('button', /EV charging/i)).toHaveAttribute(
      'aria-pressed',
      'false',
    )
  })

  it('restores a legacy or malformed snapshot without error, as unfiltered', async () => {
    window.history.replaceState(null, '', '/')
    localStorage.setItem(
      'ehparkleh:last',
      JSON.stringify({ ...filteredSnapshot(), filters: 'not-an-object' }),
    )
    goOffline()
    vi.stubGlobal('fetch', vi.fn())

    try {
      render(<App />)

      // Without trustworthy filter data the restore falls back to today's
      // behaviour: unfiltered defaults, no crash.
      expect(await screen.findByText('EV carpark')).toBeInTheDocument()
      expect(screen.queryByText(/^Showing .* only$/)).not.toBeInTheDocument()
      expect(filterControl('button', /EV charging/i)).toHaveAttribute(
        'aria-pressed',
        'false',
      )
      expect(lastMapProps()?.osmParking).toHaveLength(1)
      expect(spotsNearby(2)).toBeInTheDocument()
    } finally {
      goOnline()
    }
  })
})

describe('App map popup ranks', () => {
  // Popups are numbered from the same sorted order the list shows, so a
  // price/availability sort must renumber the pins the user sees numbered.
  it('hands Map ranks that track the sorted list order', async () => {
    const rate = (firstHour: number) => ({
      known: true,
      summary: `$${firstHour} first hr`,
      first_hour: firstHour,
      subsequent_half_hour: null,
      weekday_raw: null,
      saturday_raw: null,
      sunday_ph_raw: null,
    })
    const dear = { ...carpark('dear', 'Dear block'), distance_m: 100, rate: rate(9) }
    const cheap = { ...carpark('cheap', 'Cheap block'), distance_m: 100, rate: rate(1) }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks') ? okJson([dear, cheap]) : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText('Dear block')

    // Distance sort with equal distances keeps backend order.
    const ranksBefore = (lastMapProps() ?? {}) as { ranks?: Record<string, number> }
    expect(ranksBefore.ranks).toEqual({ dear: 1, cheap: 2 })

    fireEvent.change(screen.getByRole('combobox', { name: 'Sort' }), {
      target: { value: 'price' },
    })

    // The list reorders (cheapest first) and the pins are renumbered to match.
    const cheapEl = screen.getByText('Cheap block')
    const dearEl = screen.getByText('Dear block')
    expect(cheapEl.compareDocumentPosition(dearEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const ranksAfter = (lastMapProps() ?? {}) as { ranks?: Record<string, number> }
    expect(ranksAfter.ranks).toEqual({ cheap: 1, dear: 2 })
  })
})

describe('App saved carparks', () => {
  it('keeps a starred carpark, lists it with a live count, and survives a reload', async () => {
    const starred = { ...carpark('cp-678a', 'Blk 678A CCK Crescent'), lots_available: 62 }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson([starred], liveHeaders(Date.now() + 60_000))
          : okJson([]),
      ),
    )
    const { unmount } = render(<App />)
    await screen.findByText('Blk 678A CCK Crescent')

    // The star waits in the opened card.
    fireEvent.click(screen.getByRole('button', { name: /open blk 678a cck crescent/i }))
    fireEvent.click(screen.getByRole('button', { name: /save carpark/i }))
    fireEvent.click(screen.getByRole('button', { name: /^saved · 1$/i }))

    expect(screen.getByText('Blk 678A CCK Crescent')).toBeInTheDocument()
    expect(screen.getByText('062')).toBeInTheDocument()
    expect(screen.getByText('steady, got lots !')).toBeInTheDocument()

    // The star is what persists, not the search that happened to be on screen.
    const stored = JSON.parse(localStorage.getItem('ehparkleh:favourites') || 'null')
    expect(stored.items.map((i: { id: string }) => i.id)).toEqual(['cp-678a'])
    expect(stored.items[0].title).toBe('Blk 678A CCK Crescent')

    unmount()
    render(<App />)
    fireEvent.click(screen.getByRole('button', { name: /^saved · 1$/i }))
    expect(await screen.findByText('Blk 678A CCK Crescent')).toBeInTheDocument()
  })

  it('offers an empty Saved view rather than an invented one', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => okJson([])))
    render(<App />)
    await screen.findByText(/No public carpark here leh/i)

    fireEvent.click(screen.getByRole('button', { name: /^saved$/i }))
    expect(screen.getByText('Nothing saved yet')).toBeInTheDocument()
    // The hint names the exact gesture, in the captain's words.
    expect(screen.getByText('Tap the star on the carpark to save it.')).toBeInTheDocument()
    // No prediction, ever, from a list with no history behind it.
    expect(screen.queryByText(/usually fills/i)).not.toBeInTheDocument()
  })
})

describe('App desktop rail', () => {
  const results = () =>
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson(
              [
                { ...carpark('cp-full', 'Lot One MSCP'), lots_available: 0, distance_m: 80 },
                { ...carpark('cp-free', 'Blk 611A CCK Street 62'), lots_available: 104, distance_m: 610 },
              ],
              liveHeaders(Date.now() + 60_000),
            )
          : okJson([]),
      ),
    )

  it('floats the rail over a full-width map, with one search pill holding Near me and Filters', async () => {
    results()
    const { container } = render(<App />)
    await screen.findByText('Lot One MSCP')

    const rail = container.querySelector('[data-rail]') as HTMLElement
    expect(rail.className).toContain('glass-rail')
    expect(rail.className).toMatch(/(^|\s)absolute(\s|$)/)
    // The map is not squeezed beside the rail: it fills the window under it.
    const map = screen.getByRole('region', { name: 'Map of nearby carparks' })
    expect(map.className).toMatch(/inset-0/)

    // One pill: the field, Near me and Filters all inside it.
    const pill = screen.getByRole('combobox', { name: /search a destination/i }).closest('.glass-pill') as HTMLElement
    expect(pill).not.toBeNull()
    expect(within(pill).getByRole('button', { name: 'Near me' })).toBeInTheDocument()
    expect(within(pill).getByRole('button', { name: /^filters/i })).toBeInTheDocument()

    // The legend starts past the rail instead of hiding under it.
    expect((container.querySelector('[data-map-legend]') as HTMLElement).style.left).toBe('432px')
  })

  it('wraps its one chip row instead of scrolling it sideways', async () => {
    results()
    render(<App />)
    await screen.findByText('Lot One MSCP')

    const chips = screen.getByRole('group', { name: 'Quick filters' })
    expect(chips.className).toMatch(/flex-wrap/)
    expect(chips.className).not.toMatch(/overflow-x-auto/)
    expect(within(chips).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'All',
      'HDB',
      'Has lots',
      'EV',
      'Malls',
    ])
  })

  it('lists the phone cards, best bet first, with the old tabs, bands and bar gone', async () => {
    results()
    const { container } = render(<App />)
    await screen.findByText('Lot One MSCP')

    expect(spotsNearby(2)).toBeInTheDocument()
    expect(container.querySelectorAll('[data-led-tile]')).toHaveLength(2)
    expect(ledTags()).toEqual(['LIVE', 'LIVE'])
    // Saved is a pill in the header now, not a Nearby/Saved tab pair.
    expect(screen.queryByRole('button', { name: /^nearby$/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^saved$/i })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByRole('button', { name: /nearest with lots/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/reporting a free lot/i)).not.toBeInTheDocument()
  })

  it('keeps Install the app and Buy me a coffee in the rail footer', async () => {
    results()
    render(<App />)
    await screen.findByText('Lot One MSCP')

    const coffee = screen.getByRole('link', { name: /buy me a coffee/i })
    expect(coffee.closest('footer')).not.toBeNull()
    expect(coffee.closest('header')).toBeNull()
  })
})

describe('App mobile header', () => {
  it('gives the phone signboard the wordmark alone', async () => {
    stubPhone()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks') ? okJson([carpark('cp-1', 'Carpark 1')]) : okJson([]),
      ),
    )
    const { container } = render(<App />)
    await screen.findByText('Carpark 1')
    await vi.waitFor(() =>
      expect(screen.queryByText('checking lots…')).not.toBeInTheDocument(),
    )

    fireEvent.click(screen.getByRole('button', { name: /^search again/i }))

    // The phone shows the name as real display type, and nothing else rides
    // in the bar beside it: no logo tile, no tagline.
    const heading = screen.getByRole('heading', { level: 1, name: 'EhParkLeh' })
    expect(heading.className).toMatch(/font-display/)
    expect(heading.closest('div')?.querySelector('svg')).toBeNull()
    expect(container.querySelector('[data-brand-lockup]')).toBeNull()
    expect(screen.queryByText('GOT LOT ANOT ??')).not.toBeInTheDocument()
  })
})

describe('App on a phone', () => {
  const live = (id: string, address: string, distance_m: number, lots_available: number | null) => ({
    ...carpark(id, address),
    distance_m,
    lots_available,
  })

  it('puts the map behind a results sheet once there are results, with no List and Map tabs', async () => {
    stubPhone()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks') ? okJson([carpark('cp-1', 'Carpark 1')]) : okJson([]),
      ),
    )
    const { container } = render(<App />)
    await screen.findByText('Carpark 1')

    // The map is mounted and on screen, not waiting behind a Map tab.
    expect(MapMock).toHaveBeenCalled()
    expect((lastMapProps() as unknown as { visible: boolean }).visible).toBe(true)
    expect(screen.queryByRole('button', { name: 'list' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'map' })).not.toBeInTheDocument()

    // The results live in the sheet, with a handle that works without dragging.
    const sheet = container.querySelector('[data-sheet-snap]')
    expect(sheet).not.toBeNull()
    expect(sheet?.getAttribute('data-sheet-snap')).toBe('half')
    fireEvent.click(screen.getByRole('button', { name: /results sheet/i }))
    expect(sheet?.getAttribute('data-sheet-snap')).toBe('full')

    // The search shrinks to a pill that names the place and the radius.
    expect(screen.getByRole('button', { name: /search again\. showing shared location, within 500 m/i })).toBeInTheDocument()
  })

  it('sorts best bet first by default: live lots, then no data, then full', async () => {
    stubPhone()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson(
              [
                live('full', 'Full block', 50, 0),
                live('unknown', 'No data mall', 80, null),
                live('far', 'Far block with lots', 300, 40),
                live('near', 'Near block with lots', 200, 12),
              ],
              liveHeaders(Date.now() + 60_000),
            )
          : okJson([]),
      ),
    )
    const { container } = render(<App />)
    await screen.findByText('Full block')

    expect(spotsNearby(4, 'best bet first')).toBeInTheDocument()
    const order = Array.from(container.querySelectorAll('[data-entry-id]')).map((el) =>
      el.getAttribute('data-entry-id'),
    )
    expect(order).toEqual(['near', 'far', 'unknown', 'full'])
    // The map pins are numbered in the same order.
    expect((lastMapProps() as unknown as { ranks: Record<string, number> }).ranks).toEqual({
      near: 1,
      far: 2,
      unknown: 3,
      full: 4,
    })
  })

  it('sorts best bet first on desktop too, with all four orders on offer', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson([live('full', 'Full block', 50, 0), live('near', 'Near block with lots', 200, 12)])
          : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText('Full block')

    expect(spotsNearby(2, 'best bet first')).toBeInTheDocument()
    const sortBox = screen.getByRole<HTMLSelectElement>('combobox', { name: 'Sort' })
    expect(Array.from(sortBox.options).map((o) => o.value)).toEqual([
      'best',
      'distance',
      'availability',
      'price',
    ])
    // Best bet puts the block with lots ahead of the nearer full one.
    const order = Array.from(document.querySelectorAll('[data-entry-id]')).map(
      (el) => (el as HTMLElement).dataset.entryId,
    )
    expect(order).toEqual(['near', 'full'])

    fireEvent.change(sortBox, { target: { value: 'distance' } })
    expect(spotsNearby(2, 'nearest first')).toBeInTheDocument()
  })

  it('shows the live count as the hero and no forecast line when the API sends none', async () => {
    stubPhone()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson([live('cp-1', 'Carpark 1', 120, 62)], liveHeaders(Date.now() + 60_000))
          : okJson([]),
      ),
    )
    const { container } = render(<App />)
    await screen.findByText('Carpark 1')

    expect(container.querySelector('[data-led-tile]')?.textContent).toContain('062')
    expect(container.querySelector('[data-forecast-line]')).toBeNull()
    expect(screen.queryByText('FORECAST')).not.toBeInTheDocument()
  })

  it('moves the out-of-date notice onto the numbers', async () => {
    stubPhone()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/api/carparks')
          ? okJson([live('cp-1', 'Carpark 1', 120, 62)], {
              ...liveHeaders(Date.now() + 60_000),
              'X-EhParkLeh-Availability-State': 'stale',
            })
          : okJson([]),
      ),
    )
    render(<App />)
    await screen.findByText('Carpark 1')

    expect(screen.queryByText(/Lot counts are from a recent update/i)).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: /from a recent update, may be out of date/i })).toBeInTheDocument()
  })

  it('floats the common filters as chips and keeps the rest behind Filters', async () => {
    stubPhone()
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => okJson([carpark('cp-1', 'Carpark 1')]))
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await screen.findByText('Carpark 1')

    const chips = screen.getByRole('group', { name: 'Quick filters' })
    expect(
      Array.from(chips.querySelectorAll('button')).map((b) => b.textContent),
    ).toEqual(['All', 'HDB', 'Has lots', 'EV', 'Malls'])

    fireEvent.click(screen.getByRole('button', { name: 'Filters' }))
    expect(screen.getByRole('heading', { level: 1, name: 'Filters' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /free sun/i }))
    // One more filter in force that the chip row does not show.
    expect(screen.getByRole('button', { name: 'Filters, 1 more in use' })).toBeInTheDocument()
  })
})

describe('App arrival forecast', () => {
  const live = (id: string, address: string, distance_m: number, lots_available: number | null) => ({
    ...carpark(id, address),
    distance_m,
    lots_available,
  })

  // A backend that forecasts `lots` for each carpark it knows, at the arrival
  // time it was asked about, and records every forecast request.
  const backend = (
    carparks: ReturnType<typeof live>[],
    forecast: (url: URL) => Promise<unknown> | unknown,
  ) => {
    const forecastUrls: URL[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input))
      if (url.pathname === '/api/carparks') return okJson(carparks, liveHeaders(Date.now() + 60_000))
      if (url.pathname === '/api/forecast') {
        forecastUrls.push(url)
        return forecast(url)
      }
      return okJson([])
    })
    vi.stubGlobal('fetch', fetchMock)
    return forecastUrls
  }

  const answer = (lots: Record<string, number>) => (url: URL) => {
    const at = url.searchParams.get('arrive') ?? ''
    return okJson({
      origin: at,
      at,
      forecasts: url.searchParams
        .getAll('carpark')
        .filter((id) => id in lots)
        .map((id) => ({ carpark: id, lots_available: lots[id], p10: lots[id] - 5, p90: lots[id] + 5, at })),
      unavailable: [],
      model_version: 1,
      history_to: '2026-12-14 23:45:00',
    })
  }

  const lineFor = (title: string) =>
    screen
      .getByText(title)
      .closest('[data-entry-id]')
      ?.querySelector('[data-forecast-line]') ?? null

  it('puts the forecast on its own line under the live count, tagged FORECAST', async () => {
    stubPhone()
    const asked = backend(
      [live('cp-1', 'Carpark 1', 120, 62), live('cp-2', 'Carpark 2', 300, null)],
      answer({ 'cp-1': 55 }),
    )
    const before = Date.now()
    const { container } = render(<App />)
    await screen.findByText('Carpark 1')
    const line = await vi.waitFor(() => {
      const found = lineFor('Carpark 1')
      if (!found) throw new Error('no forecast line yet')
      return found
    })

    expect(line.textContent).toMatch(/^Forecast: About 55 at \d{1,2}\.\d{2}(am|pm)FORECAST$/)
    // The live count stays the hero.
    expect(container.querySelector('[data-entry-id="cp-1"] [data-led-tile]')?.textContent).toContain('062')
    // Only carparks with a live count are asked about, all at one arrival time,
    // estimated from the distance and rounded up to 5 minutes.
    expect(asked).toHaveLength(1)
    expect(asked[0].searchParams.getAll('carpark')).toEqual(['cp-1'])
    const arrive = Date.parse(asked[0].searchParams.get('arrive') ?? '')
    expect(arrive % (5 * 60_000)).toBe(0)
    expect(arrive).toBeGreaterThanOrEqual(before + 5 * 60_000)
    expect(arrive).toBeLessThanOrEqual(Date.now() + 11 * 60_000)
    expect(lineFor('Carpark 2')).toBeNull()
  })

  it('moves a carpark that may be nearly full below one close by, and the map numbers follow', async () => {
    stubPhone()
    let release = () => {}
    const held = new Promise<void>((resolve) => (release = resolve))
    backend([live('near', 'Near block', 70, 24), live('next', 'Next block', 78, 293)], async (url) => {
      await held
      return answer({ near: 4, next: 284 })(url)
    })
    const { container } = render(<App />)
    await screen.findByText('Near block')
    const ids = () =>
      Array.from(container.querySelectorAll('[data-entry-id]')).map((el) => el.getAttribute('data-entry-id'))
    const ranks = () => (lastMapProps() as unknown as { ranks: Record<string, number> }).ranks

    // The live counts alone: both have room, so the nearest is first.
    expect(ids()).toEqual(['near', 'next'])
    expect(ranks()).toEqual({ near: 1, next: 2 })

    await act(async () => release())
    await vi.waitFor(() => expect(ids()).toEqual(['next', 'near']))
    expect(ranks()).toEqual({ next: 1, near: 2 })
  })

  it('shows no line for a carpark the backend has no forecast for', async () => {
    stubPhone()
    backend([live('cp-1', 'Carpark 1', 120, 62), live('cp-3', 'Carpark 3', 150, 30)], answer({ 'cp-1': 55 }))
    render(<App />)
    await vi.waitFor(() => {
      if (!lineFor('Carpark 1')) throw new Error('no forecast line yet')
    })
    expect(lineFor('Carpark 3')).toBeNull()
  })

  it.each([
    ['answers with an error', () => ({ ok: false, status: 503, headers: new Headers(), json: async () => ({}) })],
    ['cannot be reached', () => Promise.reject(new TypeError('Failed to fetch'))],
    ['answers with something else', () => okJson({ forecasts: [{ carpark: 'cp-1', lots_available: 'lots' }] })],
  ])('shows no line, and no guess, when the forecast %s', async (_, forecast) => {
    stubPhone()
    const asked = backend([live('cp-1', 'Carpark 1', 120, 62)], forecast)
    const { container } = render(<App />)
    await screen.findByText('Carpark 1')
    await vi.waitFor(() => expect(asked).toHaveLength(1))
    await act(async () => {})
    expect(container.querySelector('[data-forecast-line]')).toBeNull()
    expect(screen.queryByText('FORECAST')).not.toBeInTheDocument()
    expect(container.querySelector('[data-led-tile]')?.textContent).toContain('062')
  })

  it('estimates the arrival from where Near me found the driver, on desktop too', async () => {
    const asked = backend([live('cp-1', 'Carpark 1', 120, 62)], answer({ 'cp-1': 55 }))
    const { getCurrentPosition } = await import('./geo')
    // About 10 km from the carpark at (1.37, 103.85): a drive of half an hour.
    vi.mocked(getCurrentPosition).mockResolvedValueOnce({ lat: 1.37, lon: 103.94 })
    render(<App />)
    await screen.findByText('Carpark 1')
    await vi.waitFor(() => expect(asked).toHaveLength(1))

    const before = Date.now()
    fireEvent.click(screen.getByRole('button', { name: /near me/i }))
    await vi.waitFor(() => expect(asked).toHaveLength(2))
    const arrive = Date.parse(asked[1].searchParams.get('arrive') ?? '')
    expect(arrive).toBeGreaterThanOrEqual(before + 30 * 60_000)
    expect(arrive).toBeLessThanOrEqual(Date.now() + 36 * 60_000)
    // Desktop reuses the phone card, so the line shows there as well.
    await vi.waitFor(() => {
      if (!lineFor('Carpark 1')) throw new Error('no forecast line yet')
    })
  })
})

describe('App Trip mode', () => {
  const live = (id: string, address: string, distance_m: number, lots_available: number | null) => ({
    ...carpark(id, address),
    distance_m,
    lots_available,
  })

  const backend = (carparks: ReturnType<typeof live>[], forecastLots: Record<string, number>) => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input))
      if (url.pathname === '/api/carparks') return okJson(carparks, liveHeaders(Date.now() + 60_000))
      if (url.pathname === '/api/forecast') {
        const at = url.searchParams.get('arrive') ?? ''
        return okJson({
          forecasts: url.searchParams
            .getAll('carpark')
            .filter((id) => id in forecastLots)
            .map((id) => ({ carpark: id, lots_available: forecastLots[id], at })),
        })
      }
      return okJson([])
    })
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  const panel = () => document.querySelector<HTMLElement>('[data-trip-panel]')

  it('starts a trip from Go on a phone card, which still opens Google Maps', async () => {
    stubPhone()
    backend([live('cp-1', 'Carpark 1', 120, 62)], { 'cp-1': 55 })
    render(<App />)
    await screen.findByText('Carpark 1')
    expect(panel()).toBeNull()

    const go = screen.getByRole('link', { name: 'Go to Carpark 1 with Google Maps' })
    expect(go).toHaveAttribute('href', 'https://www.google.com/maps/dir/?api=1&destination=1.37,103.85')
    expect(go).toHaveAttribute('target', '_blank')
    fireEvent.click(go)

    expect(panel()).not.toBeNull()
    expect(within(panel()!).getByText('Carpark 1')).toBeInTheDocument()
    // The card's count at once; the forecast for the trip's arrival after its check.
    expect(panel()!.querySelector('[data-led-tile]')?.textContent).toContain('062')
    await vi.waitFor(() => expect(panel()!.dataset.outlook).toBe('good'))
    const stored = JSON.parse(localStorage.getItem('ehparkleh:trip') ?? 'null')
    expect(stored).toMatchObject({ v: 1, nav: 'gmaps', carpark: { id: 'cp-1', title: 'Carpark 1' } })
  })

  it('starts a Waze trip from the opened card, and ends on End', async () => {
    stubPhone()
    backend([live('cp-1', 'Carpark 1', 120, 62)], {})
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open Carpark 1' }))
    fireEvent.click(screen.getByRole('link', { name: 'Waze' }))
    expect(JSON.parse(localStorage.getItem('ehparkleh:trip') ?? 'null')?.nav).toBe('waze')

    fireEvent.click(within(panel()!).getByRole('button', { name: 'End trip to Carpark 1' }))
    expect(panel()).toBeNull()
    expect(localStorage.getItem('ehparkleh:trip')).toBeNull()
  })

  it('brings a running trip back after a reload, in the desktop rail too', async () => {
    backend([live('cp-1', 'Carpark 1', 120, 62)], { 'cp-1': 3 })
    localStorage.setItem(
      'ehparkleh:trip',
      JSON.stringify({
        v: 1,
        carpark: { id: 'cp-1', title: 'Carpark 1', lat: 1.37, lon: 103.85 },
        nav: 'gmaps',
        startedAt: Date.now(),
        arrive: Date.now() + 20 * 60_000,
        reading: null,
        warned: false,
        warning: null,
      }),
    )
    const { container } = render(<App />)
    expect(container.querySelector('[data-rail] [data-trip-panel]')).not.toBeNull()
    await vi.waitFor(() => expect(panel()!.dataset.outlook).toBe('full'))
  })
})
