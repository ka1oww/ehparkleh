import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'
import type { Carpark } from './types'
import SmoothWheelZoom from './smoothWheelZoom'

const leaflet = vi.hoisted(() => {
  const map = {
    container: null as HTMLElement | null,
    addHandler: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    fitBounds: vi.fn(),
    invalidateSize: vi.fn(),
    scrollWheelZoom: { enable: vi.fn() },
    setView: vi.fn((_center?: unknown, _zoom?: number) => map),
  }
  const cluster = {
    addTo: vi.fn(),
    addLayers: vi.fn(),
    clearLayers: vi.fn(),
    zoomToShowLayer: vi.fn((_marker: unknown, done: () => void) => done()),
  }
  cluster.addTo.mockReturnValue(cluster)
  const marker = () => {
    const popup = { setContent: vi.fn(), isOpen: vi.fn(() => false) }
    const result = {
      popup,
      bindPopup: vi.fn(),
      getPopup: vi.fn(() => popup),
      on: vi.fn(),
      openPopup: vi.fn(),
      setIcon: vi.fn(),
    }
    result.bindPopup.mockReturnValue(result)
    result.on.mockReturnValue(result)
    return result
  }
  const circleMarker = () => {
    const result = { addTo: vi.fn(), bindPopup: vi.fn(), remove: vi.fn() }
    result.addTo.mockReturnValue(result)
    result.bindPopup.mockReturnValue(result)
    return result
  }
  return {
    cluster,
    L: {
      circleMarker: vi.fn(circleMarker),
      control: {
        zoom: vi.fn(() => ({ addTo: vi.fn() })),
        attribution: vi.fn(() => ({ addTo: vi.fn() })),
      },
      // A custom control: addTo runs its onAdd and mounts the result in the
      // map's container, as Leaflet would.
      Control: {
        extend: vi.fn(
          (proto: { onAdd: (m: typeof map) => HTMLElement }) =>
            class {
              options: unknown
              constructor(options?: unknown) {
                this.options = options
              }
              addTo(m: typeof map) {
                m.container?.append(proto.onAdd(m))
                return this
              }
            },
        ),
      },
      divIcon: vi.fn((options: unknown) => options),
      latLngBounds: vi.fn((points: unknown) => points),
      map: vi.fn((el: HTMLElement) => {
        map.container = el
        return map
      }),
      marker: vi.fn(marker),
      markerClusterGroup: vi.fn(() => cluster),
      tileLayer: vi.fn(() => ({ addTo: vi.fn() })),
      // Imported for its side effect on the map wiring: smoothWheelZoom
      // extends this and registers itself through addHandler.
      Handler: class {
        _map?: unknown
        constructor(map?: unknown) {
          this._map = map
        }
        enable() {}
        disable() {}
      },
      Util: { requestAnimFrame: vi.fn(() => 0), cancelAnimFrame: vi.fn() },
      DomEvent: {
        stop: vi.fn(),
        getWheelDelta: vi.fn(() => 0),
        on: vi.fn(),
        off: vi.fn(),
        disableClickPropagation: vi.fn(),
        disableScrollPropagation: vi.fn(),
      },
    },
    map,
  }
})

vi.mock('leaflet', () => ({ default: leaflet.L }))
vi.mock('leaflet.markercluster', () => ({}))

import Map from './Map'

const carpark = (overrides: Partial<Carpark> = {}): Carpark => ({
  id: 'cp-1',
  name: null,
  address: 'Block 1',
  lat: 1.37,
  lon: 103.85,
  distance_m: 100,
  lots_available: 10,
  total_lots: 20,
  type: 'Multi-storey',
  category: 'HDB',
  rate: {
    known: true,
    summary: '$0.60 per 30 min',
    first_hour: 1.2,
    subsequent_half_hour: 0.6,
    weekday_raw: null,
    saturday_raw: null,
    sunday_ph_raw: null,
  },
  free_parking_info: null,
  sources: [],
  ev: false,
  ev_total: null,
  ev_available: null,
  ev_operators: [],
  ev_max_power_kw: null,
  carwash: false,
  carwash_operator: null,
  ...overrides,
})

const props = (overrides: Partial<React.ComponentProps<typeof Map>> = {}) => ({
  center: { lat: 1.37, lon: 103.85 },
  carparks: [carpark()],
  osmParking: [],
  selected: null,
  onSelect: vi.fn(),
  userLocation: null,
  visible: true,
  ...overrides,
})

describe('Map zoom feel', () => {
  beforeEach(() => vi.clearAllMocks())

  // Google Maps zooms the wheel continuously, cursor-anchored and animated.
  // The debounced stock handler cannot do that, so the map swaps in
  // SmoothWheelZoom under Leaflet's own handler name and turns the built-in
  // off. zoomSnap stays non-zero for pinch settle / fitBounds; touch is not
  // part of this wiring at all (the smooth handler only listens to `wheel`).
  it('creates the map with Google-style smooth wheel zoom wired in', () => {
    render(<Map {...props()} />)

    const options = (leaflet.L.map.mock.calls[0] as unknown[])[1] as Record<string, unknown>
    expect(options.scrollWheelZoom).toBe(false)
    expect(options.smoothWheelZoom).toBe(true)
    expect(options.wheelPxPerZoomLevel).toBe(140)
    expect(options.zoomSnap).toBe(0.25)
    expect(options.zoomDelta).toBe(1)
    // The old debounce knob has no meaning without the debounced handler.
    expect(options.wheelDebounceTime).toBeUndefined()
    expect(options.zoomControl).toBe(false)
  })

  it('enables the smooth handler registered under Leaflet\u2019s scrollWheelZoom name', () => {
    render(<Map {...props()} />)

    expect(leaflet.map.addHandler).toHaveBeenCalledWith('scrollWheelZoom', SmoothWheelZoom)
    expect(leaflet.map.scrollWheelZoom.enable).toHaveBeenCalledTimes(1)
  })
})

describe('Map popup navigation links', () => {
  beforeEach(() => vi.clearAllMocks())

  // The popup's go-action is a Google Maps deep link, but "Confirm ah" alone
  // named no destination while "Waze" beside it did, so it read as missing.
  it('names Google Maps on the popup go-action, alongside Waze', () => {
    render(<Map {...props({ carparks: [carpark({ lat: 1.37, lon: 103.85 })] })} />)

    const html = leaflet.L.marker.mock.results[0].value.bindPopup.mock.calls[0][0] as string
    expect(html).toContain('https://www.google.com/maps/dir/?api=1&destination=1.37,103.85')
    expect(html).toContain('GOOGLE MAPS')
    expect(html).toContain('aria-label="Confirm ah \u2014 navigate with Google Maps"')
    expect(html).toContain('https://www.waze.com/ul?ll=1.37,103.85&navigate=yes')
  })

  it('names Google Maps on an OSM pin popup too', () => {
    render(
      <Map
        {...props({
          carparks: [],
          osmParking: [
            { id: 'osm_1', name: 'Blk 1 Carpark', lat: 1.37, lon: 103.85, distance_m: 90, source: 'osm', fee: null, parking_type: null, capacity: null },
          ],
        })}
      />,
    )

    const html = leaflet.L.marker.mock.results[0].value.bindPopup.mock.calls[0][0] as string
    expect(html).toContain('https://www.google.com/maps/dir/?api=1&destination=1.37,103.85')
    expect(html).toContain('GOOGLE MAPS')
  })
})

describe('Map marker and viewport updates', () => {
  beforeEach(() => vi.clearAllMocks())

  it('keeps a driver-adjusted viewport and cluster when selection or an equivalent refetch changes UI state', () => {
    const first = props()
    const { rerender } = render(<Map {...first} />)
    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(1)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)

    // This call stands in for a deliberate pan/zoom by the driver.
    leaflet.map.setView([1.31, 103.82], 16)
    rerender(<Map {...props({ selected: 'cp-1' })} />)
    rerender(<Map {...props({ carparks: [{ ...carpark() }] })} />)

    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(1)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)
    expect(leaflet.map.setView).toHaveBeenCalledTimes(2)
  })

  it('updates availability pins without reframing, then frames a genuinely changed spatial result set', () => {
    const { rerender } = render(<Map {...props()} />)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)

    rerender(<Map {...props({ carparks: [carpark({ lots_available: 1 })] })} />)
    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(2)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)

    rerender(<Map {...props({ carparks: [carpark({ lat: 1.38 })] })} />)
    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(3)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(2)
  })

  it('does not rebuild or reframe an equivalent response whose entries arrive in a different order', () => {
    const first = carpark({ id: 'cp-1', lat: 1.37 })
    const second = carpark({ id: 'cp-2', lat: 1.38 })
    const { rerender } = render(<Map {...props({ carparks: [first, second] })} />)
    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(1)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)

    rerender(<Map {...props({ carparks: [second, first] })} />)

    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(1)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)
  })
})

describe('Map framing vs the late OSM layer', () => {
  beforeEach(() => vi.clearAllMocks())

  const osmPin = (id: string, lat = 1.36, lon = 103.84) => ({
    id,
    name: `OSM ${id}`,
    lat,
    lon,
    distance_m: 90,
    source: 'osm',
    fee: null,
    parking_type: null,
    capacity: null,
  })

  // App publishes primary results first and lets the Overpass layer fill in up
  // to OSM_TIMEOUT_MS later — possibly while the driver is already panning.
  // Reframing when it lands would yank the viewport (the setView call here
  // stands in for that manual movement), so OSM arrival alone must never fit.
  it('adds late-arriving OSM pins without reframing the viewport', () => {
    const { rerender } = render(<Map {...props()} />)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)

    leaflet.map.setView([1.31, 103.82], 16)
    rerender(<Map {...props({ osmParking: [osmPin('osm_1')] })} />)

    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(2)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)
  })

  it('still frames a genuinely changed destination or result set alongside OSM pins', () => {
    const { rerender } = render(<Map {...props({ osmParking: [osmPin('osm_1')] })} />)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)

    rerender(
      <Map
        {...props({
          center: { lat: 1.4, lon: 103.9 },
          carparks: [carpark({ id: 'cp-2', lat: 1.41, lon: 103.91 })],
          osmParking: [osmPin('osm_1')],
        })}
      />,
    )

    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(2)
  })
})

describe('Map popup numbering', () => {
  beforeEach(() => vi.clearAllMocks())

  const popupHtml = () =>
    leaflet.L.marker.mock.results[0].value.bindPopup.mock.calls[0][0] as string

  // The list numbers cards by the current sort; popups must carry the same
  // number, not the backend distance order they happen to arrive in.
  it('numbers a popup by the sorted list rank, not backend order', () => {
    render(
      <Map {...props({ carparks: [carpark({ id: 'cp-9', address: 'Sorted Block' })], ranks: { 'cp-9': 12 } })} />,
    )

    expect(popupHtml()).toContain('12. Sorted Block')
  })

  // A sort toggle only changes a label. Rebuilding the cluster for it would
  // close whatever popup the driver has open (and drop every marker), so the
  // existing popup is rewritten in place instead — including a selected pin's.
  it('renumbers a re-sorted pin in place, without rebuilding the markers', () => {
    const { rerender } = render(
      <Map
        {...props({
          carparks: [carpark({ id: 'cp-1', address: 'Rank Block' })],
          ranks: { 'cp-1': 3 },
          selected: 'cp-1',
        })}
      />,
    )
    expect(popupHtml()).toContain('3. Rank Block')
    const pin = leaflet.L.marker.mock.results[0].value
    expect(pin.openPopup).toHaveBeenCalled()

    rerender(
      <Map
        {...props({
          carparks: [carpark({ id: 'cp-1', address: 'Rank Block' })],
          ranks: { 'cp-1': 1 },
          selected: 'cp-1',
        })}
      />,
    )

    expect(leaflet.cluster.clearLayers).toHaveBeenCalledTimes(1)
    expect(leaflet.map.fitBounds).toHaveBeenCalledTimes(1)
    expect(leaflet.L.marker).toHaveBeenCalledTimes(1)
    const contents = pin.popup.setContent.mock.calls.map((c: unknown[]) => String(c[0]))
    expect(contents[contents.length - 1]).toContain('1. Rank Block')
    expect(contents[contents.length - 1]).not.toContain('3. Rank Block')
  })

  it('falls back to arrival order when no rank is provided', () => {
    render(<Map {...props({ carparks: [carpark({ id: 'cp-x', address: 'Plain Block' })] })} />)

    expect(popupHtml()).toContain('1. Plain Block')
  })
})

describe('Map credits', () => {
  beforeEach(() => vi.clearAllMocks())

  // Desktop keeps Leaflet's credits line, without Leaflet's own name and flag.
  it('shows the credits line without the Leaflet prefix on desktop', () => {
    const { container } = render(<Map {...props()} />)

    const options = (leaflet.L.map.mock.calls[0] as unknown[])[1] as Record<string, unknown>
    expect(options.attributionControl).toBe(false)
    expect(leaflet.L.control.attribution).toHaveBeenCalledWith({ prefix: false })
    expect(leaflet.L.Control.extend).not.toHaveBeenCalled()
    expect(container.querySelector('.ehp-credits')).toBeNull()
  })

  // The phone folds them behind (i), but the providers' credits, links
  // included, are still in the document a tap away.
  it('keeps every map credit in the document when folded on a phone', () => {
    const { container, getByRole } = render(<Map {...props({ compactCredits: true })} />)

    expect(leaflet.L.control.attribution).not.toHaveBeenCalled()
    const credits = container.querySelector('.ehp-credits__text')
    expect(credits).not.toBeNull()
    expect(credits?.textContent).toContain('Stadia Maps')
    expect(credits?.textContent).toContain('OpenMapTiles')
    expect(credits?.textContent).toContain('OpenStreetMap contributors')
    expect(credits?.textContent).not.toContain('Leaflet')
    expect(getByRole('button', { name: 'Map credits' })).toHaveAttribute('aria-expanded', 'false')
    // A tap or drag on the map folds the credits again.
    expect(leaflet.map.on).toHaveBeenCalledWith('click dragstart', expect.any(Function))
  })
})
