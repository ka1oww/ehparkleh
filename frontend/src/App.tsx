import { useState, useEffect, useLayoutEffect, useMemo, useCallback, useRef, lazy, Suspense, type MouseEvent } from 'react'
import { ChevronDown, Coffee, AlertCircle, ArrowRight, ArrowLeft, WifiOff, Loader2, Star, X } from 'lucide-react'
import { getCurrentPosition } from './geo'
import { isPlaceSearchDown, PLACE_SEARCH_DOWN_MESSAGE } from './placeSearch'
import { cn } from '@/lib/utils'
import { SearchBar } from '@/components/SearchBar'
import { MAX_RADIUS } from '@/components/RadiusSelect'
import { BrandLockup } from '@/components/BrandMark'
import { SplashScreen } from '@/components/SplashScreen'
import { MobileCarparkCard } from '@/components/MobileCarparkCard'
import { ResultsSheet } from '@/components/ResultsSheet'
import { sheetHeights, type SheetSnap } from './sheet'
import { FiltersButton, FiltersDialog, MobileFilterChips } from '@/components/MobileFilters'
import { hiddenFilterCount, type FilterHandlers } from './filterState'
import { SavedList, type LiveCount } from '@/components/SavedList'
import { StaleNotice, StaleFootnote } from '@/components/StaleNotice'
import { Skeleton } from '@/components/ui/skeleton'
import { useSavedCarparks, type SavedCarparkInput } from './useSavedCarparks'
import { useRecentSearches } from './useRecentSearches'
import { InstallLink, InstallPrompt } from '@/components/InstallPrompt'
import { readInstallPromptShown } from './useInstallPrompt'
import { activeFilterLabel } from './filterLabel'
import { noPriceText, priceValue } from './pricing'
import { sortBestBet } from './bestBet'
import { estimateArrival } from './arrival'
import { fetchForecasts, type ForecastRequest } from './forecast'
import { TripPanel } from '@/components/TripPanel'
import { TripPushSheet, type FirstGoCard } from '@/components/TripPushSheet'
import { useTrip } from './useTrip'
import type { NavApp } from './trip'
import {
  liveFeedFreshness,
  nextLiveFeedFreshnessTransition,
  readLiveFeedSnapshot,
  SAVED_FEED_FRESHNESS,
  type LiveFeedSnapshot,
} from './freshness'
import type {
  Carpark,
  CarparkForecast,
  OsmParking,
  Suggestion,
  GeocodeResult,
  LatLon,
  ParkingEntry,
} from './types'

// Leaflet + the map are code-split: the list is what renders first (and is the
// default mobile tab), so the ~180 KB map bundle is fetched only when a search
// sets a center or the user opens the map tab.
const Map = lazy(() => import('./Map'))
const MOBILE_MEDIA_QUERY = '(max-width: 767.98px)'

// Backend base URL. Override via VITE_API_BASE in frontend/.env; falls back to
// the deployed Render backend so existing builds keep working unchanged.
const API_BASE = import.meta.env.VITE_API_BASE || 'https://ehparkleh-backend.onrender.com'

// Distance (m) below which a live-OSM pin is treated as the same carpark as an
// already-deduped enriched entry, and dropped. The authoritative rule now lives
// server-side in `/api/parking/osm`, which suppresses pins within the build's
// own wider merge radius; this narrower client check stays as a harmless
// backstop for cached responses from an older backend.
const OSM_DEDUP_M = 60
// OSM is a useful supplemental layer, but primary carpark results must not wait
// for Overpass during a slow or failed request. This bound only abandons the
// optional layer — primary results render as soon as they arrive regardless —
// so it is sized to outlast the backend's serial Overpass mirror fallback
// (total budget 13s, which that walk can no longer overrun) instead of cutting
// it off mid-recovery.
const OSM_TIMEOUT_MS = 15_000

// The splash is a hand-off, not a wait. If the first search is genuinely slow
// (a cold backend, a bad connection), the list's own loading copy says so far
// better than a static board can, so the splash stands down and lets it.
const SPLASH_MAX_MS = 2_500

function osmSearchKey(lat: number, lon: number, radius: number) {
  return `${lat}:${lon}:${radius}`
}

async function fetchOptionalOsm(url: string, searchSignal: AbortSignal) {
  const controller = new AbortController()
  const cancel = () => controller.abort()
  const timeout = setTimeout(cancel, OSM_TIMEOUT_MS)
  if (searchSignal.aborted) cancel()
  else searchSignal.addEventListener('abort', cancel, { once: true })

  try {
    const response = await fetch(url, { signal: controller.signal })
    if (!response.ok) return { ok: false as const, data: [] as OsmParking[] }
    // A stale-cache response (X-EhParkLeh-Osm-State: stale) is deliberately
    // treated the same as a fresh one: OSM parking infrastructure changes on
    // the order of weeks, so a snapshot a few minutes old is real data, not a
    // failure the user needs warning about.
    return {
      ok: true as const,
      data: (await response.json()) as OsmParking[],
    }
  } catch {
    return { ok: false as const, data: [] as OsmParking[] }
  } finally {
    clearTimeout(timeout)
    searchSignal.removeEventListener('abort', cancel)
  }
}

// Stable identity so hiding the OSM layer while a filter is active doesn't
// itself churn the `allParking` memo (and the Map's props) every render.
const EMPTY_OSM: OsmParking[] = []

// Rough great-circle distance in metres.
function metresBetween(aLat: number, aLon: number, bLat: number, bLon: number): number {
  const R = 6371000
  const p1 = (aLat * Math.PI) / 180
  const p2 = (bLat * Math.PI) / 180
  const dp = ((bLat - aLat) * Math.PI) / 180
  const dl = ((bLon - aLon) * Math.PI) / 180
  const x = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2
  return 2 * R * Math.asin(Math.sqrt(x))
}

// 'best' (best bet first) is the default order on the phone and on desktop.
type SortKey = 'best' | 'distance' | 'availability' | 'price'
type View = 'list' | 'saved'

// What the list eyebrow says the order is. The artboard writes "NEAREST
// FIRST"; the app can sort three ways, so the eyebrow has to tell the truth
// about which one is in force.
const SORT_EYEBROW: Record<SortKey, string> = {
  best: 'best bet first',
  distance: 'nearest first',
  availability: 'most lots first',
  price: 'cheapest first',
}

// The search radius, as the empty state says it out loud.
function fmtRadius(m: number): string {
  return m >= 1000 ? `${m / 1000} km` : `${m} m`
}


type SearchFilters = {
  radius: number
  category: string | null
  freeSunPh: boolean
  hasLots: boolean
  hasEv: boolean
  hasCarwash: boolean
}

// What `ehparkleh:last` holds. `filters` records which search produced the
// stored rows, so a restored board can put the chips back and say "Showing X
// only" instead of presenting a filtered subset as the whole picture.
type RestorableSnapshot = {
  carparks?: Carpark[]
  osmParking?: OsmParking[]
  center?: LatLon
  ts?: number
  filters?: Partial<SearchFilters>
  /** What the phone's search pill called this place. */
  label?: string
} | null

// Read the last-session snapshot, but only when this open will actually use
// it: a shared ?lat/lon URL must stay reproducible and ignore stored filters.
function readRestorableSnapshot(): RestorableSnapshot {
  try {
    const sp = new URLSearchParams(window.location.search)
    if (
      Number.isFinite(parseFloat(sp.get('lat') ?? '')) &&
      Number.isFinite(parseFloat(sp.get('lon') ?? ''))
    ) {
      return null
    }
    const snap: RestorableSnapshot = JSON.parse(localStorage.getItem('ehparkleh:last') || 'null')
    return snap?.center ? snap : null
  } catch {
    return null
  }
}

// More live lots first; entries without live data (OSM / unknown) sink.
function availValue(e: ParkingEntry): number {
  return e.source === 'hdb' && e.lots_available != null ? e.lots_available : -1
}

// What a card knows about a carpark when its star is pressed, and what the
// Saved view then has to work with on its own.
function savedInputFor(entry: ParkingEntry): SavedCarparkInput {
  if (entry.source === 'osm') {
    return {
      id: entry.id,
      title: entry.name,
      lat: entry.lat,
      lon: entry.lon,
      subLabel: entry.parking_type ?? 'No live lot count',
      lots: null,
      total: null,
    }
  }
  const { rate } = entry
  const price = rate.known ? rate.summary : rate.season_only ? noPriceText(rate) : null
  const parts = [entry.category, price].filter(Boolean)
  return {
    id: entry.id,
    title: entry.address,
    lat: entry.lat,
    lon: entry.lon,
    subLabel: parts.length > 0 ? parts.join(' · ') : entry.type,
    lots: entry.lots_available,
    total: entry.total_lots,
  }
}

// The floating glass rail's footprint on desktop: 16px inset plus 400px wide,
// with 16px of air beside it. The legend and the map's framing start after it.
const RAIL_CLEARANCE = 432

function MapLegend() {
  const items = [
    { color: '#1C6E4A', label: 'Destination' },
    { color: '#4CE28A', label: 'Plenty' },
    { color: '#E8A020', label: 'Filling' },
    { color: '#FF6157', label: 'Full' },
    { color: '#1D3A6B', label: 'You' },
  ]
  // Leaflet's zoom control lives top-right (see Map.tsx), and the glass rail
  // floats over the map's left side, so the legend starts just past the rail.
  return (
    <div
      data-map-legend=""
      style={{ left: RAIL_CLEARANCE }}
      className="pointer-events-none absolute top-4 z-[400] flex max-w-[calc(100%-432px-4.5rem)] flex-wrap items-center gap-x-3 gap-y-1 rounded-md border-[1.5px] border-hairline bg-card/90 px-3 py-2 text-[11px] font-semibold text-slate-body shadow-sm backdrop-blur">
      {items.map((it) => (
        <span key={it.label} className="inline-flex items-center gap-1.5">
          <span
            className="size-2.5 rounded-full ring-1 ring-card"
            style={{ backgroundColor: it.color }}
          />
          {it.label}
        </span>
      ))}
    </div>
  )
}

// The parking-sign tile from the empty-state artboard: a sign on a cream
// panel, so it stays distinct from logo A's solid green tile.
function SignTile({ className }: { className?: string }) {
  return (
    <div
      className={cn(
        'flex size-[88px] items-center justify-center rounded-[20px] border-[3px] border-primary bg-panel font-display text-[42px] font-extrabold text-link',
        className,
      )}
      aria-hidden="true"
    >
      P
    </div>
  )
}

function MapFallback() {
  return (
    <div className="flex h-full items-center justify-center bg-panel/40">
      <Loader2 className="size-6 animate-spin text-link" aria-hidden="true" />
    </div>
  )
}

// CSS alone can hide the map on mobile, but would still mount it (and start the
// lazy import) behind the list. Keep it out of the mobile list-first path until
// the person deliberately chooses the Map tab. Desktop keeps the split view.
function useIsMobile() {
  const [isMobile, setIsMobile] = useState(() => window.matchMedia(MOBILE_MEDIA_QUERY).matches)

  useEffect(() => {
    const media = window.matchMedia(MOBILE_MEDIA_QUERY)
    const update = () => setIsMobile(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  return isMobile
}

export default function App() {
  const isMobile = useIsMobile()
  const [userLocation, setUserLocation] = useState<LatLon | null>(null)
  // Read by the arrival estimate when results land, which can be in the same
  // tick as the Near me fix that set it, before a re-render.
  const userLocationRef = useRef<LatLon | null>(null)
  const [view, setView] = useState<View>('list')
  // Read once per open. A filtered snapshot must put its chips back before the
  // first paint — via the initialisers below — so the "Showing X only" eyebrow,
  // the hidden OSM layer, the counts, and any background refresh all see the
  // restored filters from the start. Setting state in the restore effect
  // instead would re-trigger the debounced filter search after mount.
  const [initialSnapshot] = useState(readRestorableSnapshot)
  const snapFilters = initialSnapshot?.filters
  // Strict `=== true` / `typeof` coercions: a malformed snapshot falls back to
  // today's defaults rather than poisoning filter state.
  const [radius, setRadius] = useState(
    typeof snapFilters?.radius === 'number' ? snapFilters.radius : 500,
  )
  const [category, setCategory] = useState<string | null>(
    typeof snapFilters?.category === 'string' ? snapFilters.category : null,
  )
  const [freeSunPh, setFreeSunPh] = useState(snapFilters?.freeSunPh === true)
  const [hasLots, setHasLots] = useState(snapFilters?.hasLots === true)
  const [hasEv, setHasEv] = useState(snapFilters?.hasEv === true)
  const [hasCarwash, setHasCarwash] = useState(snapFilters?.hasCarwash === true)
  const [carparks, setCarparks] = useState<Carpark[]>([])
  // Arrival forecasts for the live results, by carpark id. Only the current
  // search's own answers ever land here; restored results have none.
  const [forecasts, setForecasts] = useState<Record<string, CarparkForecast>>({})
  const [carparksAreUnfiltered, setCarparksAreUnfiltered] = useState(
    !snapFilters ||
      ((snapFilters.category ?? null) === null &&
        !snapFilters.freeSunPh &&
        !snapFilters.hasLots &&
        !snapFilters.hasEv &&
        !snapFilters.hasCarwash),
  )
  const [osmParking, setOsmParking] = useState<OsmParking[]>([])
  const [osmUnavailable, setOsmUnavailable] = useState(false)
  const [center, setCenter] = useState<LatLon | null>(null)
  const [loading, setLoading] = useState(false)
  const [preserveResultsWhileLoading, setPreserveResultsWhileLoading] = useState(false)
  // A long request can be Render startup, empty application caches, network
  // variance, or another dependency. Keep the delayed copy causal-neutral.
  const [slowLoad, setSlowLoad] = useState(false)
  const [feedSnapshot, setFeedSnapshot] = useState<LiveFeedSnapshot | null>(null)
  const [freshnessNow, setFreshnessNow] = useState(() => Date.now())
  const [retainedResultsSaved, setRetainedResultsSaved] = useState(true)
  // When the counts currently on screen were actually fetched. The offline
  // board and the Saved view both need it to say how old a number is instead
  // of quietly presenting it as now.
  const [dataAsOf, setDataAsOf] = useState<number | null>(null)
  const [error, setError] = useState('')
  // Whether a search has run yet, so "0 results" reads as a neutral empty state
  // ("try a larger radius") rather than the initial "where are you parking" prompt.
  const [searched, setSearched] = useState(false)
  const [booting, setBooting] = useState(true)
  const [selected, setSelected] = useState<string | null>(null)
  // The order someone picked, if they picked one. Unpicked, both layouts sort
  // best bet first, as the phone always has and the desktop rail now does.
  const [sortChoice, setSortChoice] = useState<SortKey | null>(null)
  const sort: SortKey = sortChoice ?? 'best'
  // What the phone's search pill calls the place on screen ("Bishan").
  const [placeLabel, setPlaceLabel] = useState<string | null>(null)
  const pendingLabelRef = useRef<string | null>(null)
  // Phone layout: where the results sheet rests, and the two panels that open
  // over the map.
  const [sheetSnap, setSheetSnap] = useState<SheetSnap>('half')
  const [searchOpen, setSearchOpen] = useState(false)
  const [filtersOpen, setFiltersOpen] = useState(false)
  // Read once per page load, so the one-time install prompt stays up for the
  // whole visit it first appears on.
  const [installShownBefore] = useState(readInstallPromptShown)
  const { saved, isSaved, toggle: toggleSaved, remove: unsave, sync: syncSaved } = useSavedCarparks()
  const { recents, add: addRecent, clear: clearRecents } = useRecentSearches()
  const tripControls = useTrip(API_BASE)
  const { trip, start: startTrip } = tripControls
  const takeFirstGoPrompt = tripControls.push.takeFirstGoPrompt
  // The first Go's one-time card (web push), shown over the started trip.
  const [firstGoCard, setFirstGoCard] = useState<FirstGoCard | null>(null)
  const [online, setOnline] = useState(() => navigator.onLine)
  const feedFreshness = useMemo(
    () =>
      !online || retainedResultsSaved
        ? SAVED_FEED_FRESHNESS
        : liveFeedFreshness(feedSnapshot, freshnessNow),
    [feedSnapshot, freshnessNow, online, retainedResultsSaved],
  )
  const nextFreshnessTransition = useMemo(
    () =>
      !online || retainedResultsSaved
        ? null
        : nextLiveFeedFreshnessTransition(feedSnapshot, freshnessNow),
    [feedSnapshot, freshnessNow, online, retainedResultsSaved],
  )

  // In-flight request controller (so a newer search cancels an older one) and
  // the filter-change debounce timer.
  const abortRef = useRef<AbortController | null>(null)
  // Aborting saves work, but a response can still finish between an await and
  // abort. Only the newest request is allowed to publish state.
  const requestVersionRef = useRef(0)
  // Counts explicit destination changes: a text search, Near me, a suggestion
  // pick, a retry. The geocode half of a text search awaits outside
  // runSearch's request-version guard, so it compares this counter instead:
  // a newer destination must beat a slow older lookup, while a filter refetch
  // of the still-pending search's starting view must not cancel it.
  const destinationSeqRef = useRef(0)
  const debounceRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const filterEffectReadyRef = useRef(false)
  // Live search inputs let debounced work use the current place and filters,
  // never stale captures. Track OSM freshness separately because it depends
  // only on location and radius, while new-location work also carries URL,
  // snapshot, and selection-reset responsibilities.
  const centerRef = useRef<LatLon | null>(center)
  centerRef.current = center
  const searchCenterRef = useRef<LatLon | null>(null)
  const searchFiltersRef = useRef<SearchFilters>({
    radius,
    category,
    freeSunPh,
    hasLots,
    hasEv,
    hasCarwash,
  })
  searchFiltersRef.current = { radius, category, freeSunPh, hasLots, hasEv, hasCarwash }
  const lastOsmSearchKeyRef = useRef<string | null>(null)
  const pendingOsmRef = useRef(false)
  const pendingNewLocationRef = useRef(false)
  const invalidateCurrentSearch = useCallback(() => {
    abortRef.current?.abort()
    requestVersionRef.current += 1
  }, [])
  // Claim the destination for an explicit user action. Awaits performed before
  // the search starts (geocode, geolocation) compare their claim against the
  // counter afterwards and bail if a newer destination has taken over; filter
  // toggles do not claim, so they still apply to the pending lookup.
  const beginDestinationChange = useCallback(() => {
    destinationSeqRef.current += 1
    return destinationSeqRef.current
  }, [])
  // The claimer owns the loading board from the moment it claims: the lookup it
  // superseded is no longer allowed to publish its own completion, so a claim
  // that ends without a search has to put the board down itself.
  const settleDestinationClaim = useCallback(() => {
    setPreserveResultsWhileLoading(false)
    setLoading(false)
  }, [])

  // Core fetch. `newLocation` searches a fresh place (fetch OSM too, save the
  // snapshot + shareable URL, clear selection). Filter toggles pass
  // newLocation:false and only refetch carparks (OSM depends solely on
  // lat/lon/radius), unless the radius itself changed.
  const runSearch = useCallback(
    async (
      lat: number,
      lon: number,
      opts?: {
        includeOsm?: boolean
        newLocation?: boolean
        preserveResults?: boolean
        /** What the place is called, for the phone's search pill. */
        label?: string
      },
    ) => {
      const filters = searchFiltersRef.current
      const includeOsm = opts?.includeOsm ?? true
      const newLocation = opts?.newLocation ?? true
      const preserveResults = opts?.preserveResults ?? false
      // A label rides with the destination it names, through any debounced
      // refetch that carries the same destination, until it publishes.
      if (newLocation && opts?.label !== undefined) pendingLabelRef.current = opts.label
      searchCenterRef.current = { lat, lon }
      if (newLocation) destinationSeqRef.current += 1
      // A new-location search cancels any pending filter/radius refetch, so a
      // stale debounced request can't fire afterwards and snap back to the old
      // place (which would also leave the URL and data disagreeing).
      if (newLocation) {
        clearTimeout(debounceRef.current)
        pendingOsmRef.current = true
        pendingNewLocationRef.current = true
      }
      invalidateCurrentSearch()
      const ac = new AbortController()
      abortRef.current = ac
      const requestVersion = requestVersionRef.current
      setPreserveResultsWhileLoading(preserveResults)
      setLoading(true)
      setError('')
      if (includeOsm) setOsmUnavailable(false)
      try {
        const params = new URLSearchParams({
          lat: String(lat),
          lon: String(lon),
          radius: String(filters.radius),
        })
        if (filters.category) params.set('category', filters.category)
        if (filters.freeSunPh) params.set('free_sun_ph', 'true')
        if (filters.hasLots) params.set('has_lots', 'true')
        if (filters.hasEv) params.set('has_ev', 'true')
        if (filters.hasCarwash) params.set('has_carwash', 'true')

        const osmPromise = includeOsm
          ? fetchOptionalOsm(
              `${API_BASE}/api/parking/osm?lat=${lat}&lon=${lon}&radius=${filters.radius}`,
              ac.signal,
            )
          : undefined
        const response = await fetch(`${API_BASE}/api/carparks?${params.toString()}`, {
          signal: ac.signal,
        })
        // A non-OK carparks response is a server error, not an empty result: let
        // it fall to the catch so the user sees "can't reach the server" rather
        // than a misleading empty state.
        if (!response.ok) throw new Error(`carparks ${response.status}`)
        const hdbData: Carpark[] = await response.json()
        const responseSnapshot = readLiveFeedSnapshot(response.headers)

        // `AbortController` is best-effort once a response has resolved. This
        // guard prevents an older response from winning a rapid filter race.
        if (requestVersion !== requestVersionRef.current) return

        setCarparks(hdbData)
        setForecasts({})
        // The forecast line fills in after the live counts, which never wait
        // for it. The arrival time is estimated once, here, from the distance:
        // from the driver's last Near me fix if there is one, else from the
        // searched place. Carparks with no live count get no forecast.
        const forecastNow = Date.now()
        const forecastRequests: ForecastRequest[] = []
        for (const cp of hdbData) {
          if (cp.lots_available === null) continue
          const from = userLocationRef.current
          const distance = from ? metresBetween(from.lat, from.lon, cp.lat, cp.lon) : cp.distance_m
          const arrive = estimateArrival(distance, forecastNow)
          if (arrive !== null) forecastRequests.push({ id: cp.id, arrive })
        }
        if (forecastRequests.length > 0) {
          void fetchForecasts(API_BASE, forecastRequests, ac.signal).then((found) => {
            if (ac.signal.aborted || requestVersion !== requestVersionRef.current) return
            setForecasts(found)
          })
        }
        setFeedSnapshot(responseSnapshot)
        setFreshnessNow(Date.now())
        setDataAsOf(Date.now())
        setRetainedResultsSaved(false)
        setCarparksAreUnfiltered(
          filters.category === null &&
            !filters.freeSunPh &&
            !filters.hasLots &&
            !filters.hasEv &&
            !filters.hasCarwash,
        )
        if (includeOsm) {
          // Never mix OSM pins from the previous place/radius with the newly
          // published primary results. The optional layer fills in separately.
          setOsmParking([])
        }
        setCenter({ lat, lon })
        setSearched(true)
        const publishLabel = pendingLabelRef.current
        if (newLocation) {
          setSelected(null)
          setPlaceLabel(publishLabel)
          pendingNewLocationRef.current = false
          try {
            localStorage.setItem(
              'ehparkleh:last',
              JSON.stringify({
                carparks: hdbData,
                osmParking: [],
                center: { lat, lon },
                ts: Date.now(),
                label: publishLabel ?? undefined,
                // Record which search produced these rows, so a later restore
                // can present them as the filtered subset they are.
                filters: {
                  radius: filters.radius,
                  category: filters.category,
                  freeSunPh: filters.freeSunPh,
                  hasLots: filters.hasLots,
                  hasEv: filters.hasEv,
                  hasCarwash: filters.hasCarwash,
                },
              }),
            )
          } catch {
            /* storage unavailable */
          }
          // Reflect the search in the URL so results are shareable + survive refresh.
          try {
            const sp = new URLSearchParams(window.location.search)
            sp.set('lat', lat.toFixed(5))
            sp.set('lon', lon.toFixed(5))
            window.history.replaceState(null, '', `${window.location.pathname}?${sp.toString()}`)
          } catch {
            /* history unavailable */
          }
        }

        if (osmPromise) {
          void osmPromise.then((osmResult) => {
            if (
              ac.signal.aborted ||
              requestVersion !== requestVersionRef.current
            ) return
            pendingOsmRef.current = false
            if (!osmResult.ok) {
              setOsmUnavailable(true)
              return
            }
            setOsmUnavailable(false)
            setOsmParking(osmResult.data)
            lastOsmSearchKeyRef.current = osmSearchKey(lat, lon, filters.radius)
            if (newLocation) {
              try {
                localStorage.setItem(
                  'ehparkleh:last',
                  JSON.stringify({
                    carparks: hdbData,
                    osmParking: osmResult.data,
                    center: { lat, lon },
                    ts: Date.now(),
                    label: publishLabel ?? undefined,
                    filters: {
                      radius: filters.radius,
                      category: filters.category,
                      freeSunPh: filters.freeSunPh,
                      hasLots: filters.hasLots,
                      hasEv: filters.hasEv,
                      hasCarwash: filters.hasCarwash,
                    },
                  }),
                )
              } catch {
                /* storage unavailable */
              }
            }
          })
        }
      } catch (err) {
        // A superseded request was aborted on purpose; keep the loading state for
        // the newer request that replaced it.
        if ((err as { name?: string })?.name === 'AbortError' || requestVersion !== requestVersionRef.current) return
        setRetainedResultsSaved(true)
        setError("Can't reach the server right now. Please try again shortly.")
      } finally {
        if (!ac.signal.aborted && requestVersion === requestVersionRef.current) {
          setLoading(false)
          setPreserveResultsWhileLoading(false)
        }
      }
    },
    [invalidateCurrentSearch],
  )

  // Track connectivity for the offline board.
  useEffect(() => {
    const on = () => {
      setFreshnessNow(Date.now())
      setOnline(true)
    }
    const off = () => setOnline(false)
    window.addEventListener('online', on)
    window.addEventListener('offline', off)
    return () => {
      window.removeEventListener('online', on)
      window.removeEventListener('offline', off)
    }
  }, [])

  useEffect(() => {
    if (nextFreshnessTransition === null) return
    const timer = window.setTimeout(
      () => setFreshnessNow(Date.now()),
      Math.max(0, nextFreshnessTransition - Date.now() + 1),
    )
    return () => window.clearTimeout(timer)
  }, [nextFreshnessTransition])

  // Use a truthful generic message when the primary request runs long. The
  // browser cannot identify a platform wake until a response arrives.
  useEffect(() => {
    if (!loading) {
      setSlowLoad(false)
      return
    }
    const t = setTimeout(() => setSlowLoad(true), 4000)
    return () => clearTimeout(t)
  }, [loading])

  // The splash comes down the moment there is something real behind it — the
  // first results, or the first honest error — and in any case before the
  // list's own slow-load copy would have anything to say.
  useEffect(() => {
    if (searched || error) setBooting(false)
  }, [searched, error])

  useEffect(() => {
    if (!booting) return
    const t = setTimeout(() => setBooting(false), SPLASH_MAX_MS)
    return () => clearTimeout(t)
  }, [booting])

  // Initial location on cold open: a shared URL (?lat=&lon=) wins so links are
  // reproducible; otherwise restore the last snapshot (esp. useful offline),
  // refreshing it in the background when online. The snapshot's filters were
  // already folded into state by the lazy initialisers above — this effect
  // only publishes the rows themselves.
  useEffect(() => {
    try {
      const sp = new URLSearchParams(window.location.search)
      const qlat = parseFloat(sp.get('lat') ?? '')
      const qlon = parseFloat(sp.get('lon') ?? '')
      if (Number.isFinite(qlat) && Number.isFinite(qlon)) {
        runSearch(qlat, qlon, { label: 'Shared location' })
        return
      }
      const snap = initialSnapshot
      if (snap?.center) {
        setCarparks(snap.carparks || [])
        setOsmParking(snap.osmParking || [])
        setFeedSnapshot(null)
        setRetainedResultsSaved(true)
        setDataAsOf(typeof snap.ts === 'number' ? snap.ts : null)
        setCenter(snap.center)
        setSearched(true)
        const label = typeof snap.label === 'string' && snap.label ? snap.label : 'Last search'
        setPlaceLabel(label)
        pendingLabelRef.current = label
        if (navigator.onLine) {
          runSearch(snap.center.lat, snap.center.lon, { preserveResults: true, label })
        }
        return
      }
      // Nothing to load: there is no point holding a loading board over an app
      // that is already as ready as it is going to get.
      setBooting(false)
    } catch {
      /* ignore malformed snapshot / URL */
      setBooting(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Re-run the last search when a filter or the radius changes, so list + map
  // stay in sync. Debounced so rapid chip toggling issues one request, and OSM
  // is refetched only when its location or radius inputs actually change.
  useEffect(() => {
    // The location-restoration effect directly starts the first search. Do not
    // schedule the same unchanged filters again 250 ms later.
    if (!filterEffectReadyRef.current) {
      filterEffectReadyRef.current = true
      return
    }
    const target = searchCenterRef.current ?? centerRef.current
    if (!target) return
    // OSM depends only on lat/lon/radius. Compare that full key with the last
    // successful optional response, so an aborted OSM request is retried while
    // reverting a rapid radius change to a known key creates no extra request.
    pendingOsmRef.current =
      pendingNewLocationRef.current ||
      osmSearchKey(target.lat, target.lon, radius) !== lastOsmSearchKeyRef.current
    clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => {
      const c = searchCenterRef.current ?? centerRef.current
      if (!c) return
      runSearch(c.lat, c.lon, {
        includeOsm: pendingOsmRef.current,
        newLocation: pendingNewLocationRef.current,
      })
    }, 250)
    return () => clearTimeout(debounceRef.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [radius, category, freeSunPh, hasLots, hasEv, hasCarwash])

  async function handleSubmit(query: string) {
    // A text search supersedes whatever destination work ran before it, and
    // its geocode await sits outside runSearch's request-version guard. Bump
    // the destination counter here and re-check it after every await: a slow
    // geocode resolving after a newer search must bail instead of calling
    // runSearch with the old destination and silently clobbering fresher
    // results (a filter toggle in the meantime still applies — only a newer
    // destination cancels this one).
    invalidateCurrentSearch()
    const destinationSeq = beginDestinationChange()
    setSearchOpen(false)
    setLoading(true)
    // The superseded runSearch's own reset is behind a request-version guard,
    // so clear the preserve-results flag here or the loading board keeps
    // claiming it is refreshing saved spots for the rest of this search.
    setPreserveResultsWhileLoading(false)
    setError('')
    try {
      const res = await fetch(`${API_BASE}/api/geocode?q=${encodeURIComponent(query)}`)
      if (destinationSeq !== destinationSeqRef.current) return
      if (!res.ok) {
        const down = await isPlaceSearchDown(res)
        if (destinationSeq !== destinationSeqRef.current) return
        // A failed place lookup says nothing about the health of the results
        // feed: whatever is already on screen keeps its live presentation.
        setError(
          res.status === 404
            ? "Couldn't find that place. Try another search."
            : down
              ? PLACE_SEARCH_DOWN_MESSAGE
              : "Can't reach the server right now. Please try again shortly.",
        )
        setLoading(false)
        return
      }
      const { lat, lon }: GeocodeResult = await res.json()
      if (destinationSeq !== destinationSeqRef.current) return
      await runSearch(lat, lon, { label: query.trim() })
      addRecent(query, lat, lon)
    } catch {
      if (destinationSeq !== destinationSeqRef.current) return
      setError("Can't reach the server right now. Please try again shortly.")
      setLoading(false)
    }
  }

  function handlePickSuggestion(s: Suggestion) {
    setSearchOpen(false)
    runSearch(s.lat, s.lon, { label: s.address })
    addRecent(s.address, s.lat, s.lon)
  }

  function handlePickRecent(r: { query: string; lat: number; lon: number }) {
    setSearchOpen(false)
    runSearch(r.lat, r.lon, { label: r.query })
    addRecent(r.query, r.lat, r.lon)
  }

  function handleNearMe() {
    // Same discipline as handleSubmit: geolocation is an await outside
    // runSearch's guard, so a slow GPS fix resolving after a newer destination
    // was searched must bail rather than republish the old one. Claiming also
    // retires whatever request was in flight, so nothing else can still be
    // running (and owed a spinner) by the time this claim settles.
    invalidateCurrentSearch()
    const destinationSeq = beginDestinationChange()
    setSearchOpen(false)
    setError('')
    getCurrentPosition()
      .then((loc) => {
        // The fix itself is good regardless of which destination is on screen:
        // "You are here" is about the driver, not the search.
        setUserLocation(loc)
        userLocationRef.current = loc
        if (destinationSeq !== destinationSeqRef.current) return
        const inSG = loc.lat >= 1.13 && loc.lat <= 1.5 && loc.lon >= 103.55 && loc.lon <= 104.15
        if (!inSG) {
          setError('You seem to be outside Singapore. Search a place instead to see carparks there.')
          settleDestinationClaim()
          return
        }
        return runSearch(loc.lat, loc.lon, { label: 'Near me' })
      })
      .catch((err: unknown) => {
        if (destinationSeq !== destinationSeqRef.current) return
        const denied = (err as { code?: number } | null)?.code === 1
        setError(
          denied
            ? 'Location is blocked for this site. Allow it in your browser settings, then tap Near me again.'
            : "Couldn't get your location. Try again, or search a place instead.",
        )
        settleDestinationClaim()
      })
  }

  // Stable handler passed to the memoised cards: toggles the selected id. The
  // map is always on screen (behind the phone's sheet, beside the desktop
  // rail), so opening a card stays on the list it was opened from; on a phone
  // it also brings the sheet to half-way, with the map and the pin above it.
  const handleSelectEntry = useCallback(
    (id: string) => {
      setSelected((prev) => (prev === id ? null : id))
      if (isMobile) setSheetSnap('half')
    },
    [isMobile],
  )
  // A pin tapped on the phone's map opens its card; a sheet pulled all the way
  // down comes up far enough to show it.
  const handleMapSelect = useCallback((id: string | null) => {
    setSelected(id)
    if (id) {
      setView('list')
      setSheetSnap((s) => (s === 'peek' ? 'half' : s))
    }
  }, [])

  const anyFilterActive = category !== null || freeSunPh || hasLots || hasEv || hasCarwash
  const filterLabel = activeFilterLabel({ category, freeSunPh, hasLots, hasEv, hasCarwash })
  const invalidateFilterSearch = useCallback((changes: Partial<SearchFilters>) => {
    searchFiltersRef.current = { ...searchFiltersRef.current, ...changes }
    clearTimeout(debounceRef.current)
    invalidateCurrentSearch()
  }, [invalidateCurrentSearch])
  const handleCategory = useCallback((nextCategory: string | null) => {
    if (nextCategory === category) return
    invalidateFilterSearch({ category: nextCategory })
    setCategory(nextCategory)
  }, [category, invalidateFilterSearch])
  const handleFreeSunPh = useCallback((nextFreeSunPh: boolean) => {
    if (nextFreeSunPh === freeSunPh) return
    invalidateFilterSearch({ freeSunPh: nextFreeSunPh })
    setFreeSunPh(nextFreeSunPh)
  }, [freeSunPh, invalidateFilterSearch])
  const handleHasLots = useCallback((nextHasLots: boolean) => {
    if (nextHasLots === hasLots) return
    invalidateFilterSearch({ hasLots: nextHasLots })
    setHasLots(nextHasLots)
  }, [hasLots, invalidateFilterSearch])
  const handleHasEv = useCallback((nextHasEv: boolean) => {
    if (nextHasEv === hasEv) return
    invalidateFilterSearch({ hasEv: nextHasEv })
    setHasEv(nextHasEv)
  }, [hasEv, invalidateFilterSearch])
  const handleHasCarwash = useCallback((nextHasCarwash: boolean) => {
    if (nextHasCarwash === hasCarwash) return
    invalidateFilterSearch({ hasCarwash: nextHasCarwash })
    setHasCarwash(nextHasCarwash)
  }, [hasCarwash, invalidateFilterSearch])
  const handleRadius = useCallback((nextRadius: number) => {
    if (nextRadius === radius) return
    invalidateFilterSearch({ radius: nextRadius })
    setRadius(nextRadius)
  }, [invalidateFilterSearch, radius])
  const resetFilters = useCallback(() => {
    if (!anyFilterActive) return
    invalidateFilterSearch({
      category: null,
      freeSunPh: false,
      hasLots: false,
      hasEv: false,
      hasCarwash: false,
    })
    setCategory(null)
    setFreeSunPh(false)
    setHasLots(false)
    setHasEv(false)
    setHasCarwash(false)
  }, [anyFilterActive, invalidateFilterSearch])

  // The enriched dataset is already deduped, but the live OSM layer is not, so
  // drop OSM pins that sit on top of an enriched carpark (otherwise dense areas
  // render two markers for one physical carpark). Memoised so its identity is
  // stable across unrelated re-renders (selection, sort, banners).
  const dedupedOsm = useMemo(
    () =>
      osmParking.filter(
        (o) => !carparks.some((c) => metresBetween(o.lat, o.lon, c.lat, c.lon) < OSM_DEDUP_M),
      ),
    [osmParking, carparks],
  )

  // OSM entries carry no amenity or category data of their own, so they can
  // never genuinely match `has_ev` / `has_carwash` / `category` / `free_sun_ph`
  // / `has_lots` — those are all server-side filters on `carparks`, and any of
  // them can shrink that set. Deduping against a shrunk set would also
  // un-suppress OSM pins that were only hidden because the carpark sitting on
  // top of them survived the previous (looser) filter. Dropping the OSM layer
  // entirely while any filter is active fixes both: nothing is shown as
  // matching a filter it has no data for, and a filter toggle can only ever
  // remove unverified pins, never add them back.
  const visibleOsm = anyFilterActive || !carparksAreUnfiltered ? EMPTY_OSM : dedupedOsm

  const allParking: ParkingEntry[] = useMemo(
    () => [
      ...carparks.map(
        (cp): ParkingEntry => ({ ...cp, forecast: forecasts[cp.id] ?? null, source: 'hdb' }),
      ),
      ...visibleOsm.map((cp): ParkingEntry => ({ ...cp, source: 'osm' })),
    ],
    [carparks, forecasts, visibleOsm],
  )

  const sortedParking = useMemo(
    () =>
      sort === 'best'
        ? sortBestBet(allParking)
        : [...allParking].sort((a, b) => {
            if (sort === 'availability') return availValue(b) - availValue(a)
            if (sort === 'price') return priceValue(a) - priceValue(b)
            return a.distance_m - b.distance_m
          }),
    [allParking, sort],
  )

  const totalNearby = allParking.length

  // Popups must carry the number the list shows: position in the sorted view,
  // not backend distance order (they disagree under price/availability sort).
  const mapRanks = useMemo(() => {
    const ranks: Record<string, number> = {}
    for (let i = 0; i < sortedParking.length; i++) ranks[sortedParking[i].id] = i + 1
    return ranks
  }, [sortedParking])

  // Whatever the current search knows, kept for the star and the Saved view.
  const savedInputs = useMemo(() => allParking.map(savedInputFor), [allParking])
  const liveCounts = useMemo(() => {
    const counts: Record<string, LiveCount> = {}
    for (const cp of carparks) counts[cp.id] = { available: cp.lots_available, total: cp.total_lots }
    return counts
  }, [carparks])

  // Keep the saved records in step with what the app has actually seen, so a
  // carpark starred months ago still lists its name, rate and last count.
  useEffect(() => {
    syncSaved(savedInputs, dataAsOf)
  }, [savedInputs, dataAsOf, syncSaved])

  // Go on a card (or Confirm ah, or Waze) starts Trip mode for that carpark;
  // the link itself still opens the directions. The arrival time is estimated
  // here, once, the same way the card's forecast line estimates it.
  const allParkingRef = useRef(allParking)
  const dataAsOfRef = useRef(dataAsOf)
  useEffect(() => {
    allParkingRef.current = allParking
    dataAsOfRef.current = dataAsOf
  }, [allParking, dataAsOf])
  const handleGo = useCallback(
    (id: string, nav: NavApp, e?: MouseEvent<HTMLAnchorElement>) => {
      const entry = allParkingRef.current.find((c) => c.id === id)
      if (!entry) return
      const title = entry.source === 'osm' ? entry.name : entry.address
      // The first Go ever asks about warnings in Maps before the directions
      // open; the card opens them itself once the driver has answered.
      const prompt = e ? takeFirstGoPrompt() : null
      if (prompt && e) {
        e.preventDefault()
        setFirstGoCard({ kind: prompt, href: e.currentTarget.href, title })
      }
      const from = userLocationRef.current
      const distanceM = from ? metresBetween(from.lat, from.lon, entry.lat, entry.lon) : entry.distance_m
      const seenAt = dataAsOfRef.current
      const lots = entry.source === 'hdb' ? entry.lots_available : null
      startTrip({
        carpark: {
          id: entry.id,
          title,
          lat: entry.lat,
          lon: entry.lon,
        },
        nav,
        distanceM,
        // The panel shows the card's count at once; the trip's own first
        // check, which starts straight away, brings the forecast for the
        // trip's arrival time.
        reading:
          seenAt === null
            ? null
            : {
                lots,
                total: entry.source === 'hdb' ? entry.total_lots : null,
                checkedAt: seenAt,
                forecast: null,
              },
      })
    },
    [startTrip, takeFirstGoPrompt],
  )

  const handleToggleSaved = useCallback(
    (id: string) => {
      const entry = allParking.find((e) => e.id === id)
      toggleSaved(entry ? savedInputFor(entry) : { id, title: id }, dataAsOf)
    },
    [allParking, dataAsOf, toggleSaved],
  )

  // The counts on screen cannot be refreshed: everything numeric wears a tilde
  // and the offline board says why. `loading` holds it back so a background
  // refresh of restored results doesn't flash the board on its way to success.
  const showingStaleCounts =
    searched && !loading && totalNearby > 0 && (!online || retainedResultsSaved)

  const retryLastSearch = useCallback(() => {
    const c = searchCenterRef.current ?? centerRef.current
    if (!c) return
    runSearch(c.lat, c.lon, { preserveResults: true })
  }, [runSearch])

  const showingSaved = view === 'saved'
  // A phone with a place on screen gets the map-first layout: the map, a search
  // pill and filter chips over it, and the results in a sheet. Before its first
  // search a phone gets the plain column; from md up it is the glass rail.
  const mobileResults = isMobile && center !== null

  const filterState = { category, freeSunPh, hasLots, hasEv, hasCarwash, radius }
  const filterHandlers: FilterHandlers = useMemo(
    () => ({
      onCategory: handleCategory,
      onFreeSunPh: handleFreeSunPh,
      onHasLots: handleHasLots,
      onHasEv: handleHasEv,
      onHasCarwash: handleHasCarwash,
      onRadius: handleRadius,
    }),
    [handleCategory, handleFreeSunPh, handleHasLots, handleHasEv, handleHasCarwash, handleRadius],
  )
  const closeFilters = useCallback(() => setFiltersOpen(false), [])

  // Measure the phone shell: the sheet's resting heights come from its height,
  // and the search pill and chips decide how far up it may go and what the map
  // keeps clear when it frames results.
  const shellRef = useRef<HTMLDivElement>(null)
  const pillRef = useRef<HTMLDivElement>(null)
  const topControlsRef = useRef<HTMLDivElement>(null)
  const tripBoxRef = useRef<HTMLDivElement>(null)
  const sheetScrollRef = useRef<HTMLDivElement>(null)
  const railScrollRef = useRef<HTMLDivElement>(null)
  const [shellBox, setShellBox] = useState({ height: 0, pillBottom: 64, controlsBottom: 120, tripBottom: 0, tripHeight: 0 })
  useLayoutEffect(() => {
    const shell = shellRef.current
    if (!mobileResults || !shell) return
    const measure = () => {
      const top = shell.getBoundingClientRect().top
      const pill = pillRef.current?.getBoundingClientRect()
      const controls = topControlsRef.current?.getBoundingClientRect()
      const tripBox = tripBoxRef.current?.getBoundingClientRect()
      setShellBox({
        height: shell.clientHeight,
        pillBottom: pill && pill.height > 0 ? pill.bottom - top : 64,
        controlsBottom: controls && controls.height > 0 ? controls.bottom - top : 120,
        tripBottom: tripBox && tripBox.height > 0 ? tripBox.bottom - top : 0,
        // With the gap under it, as the controls column spaces its rows.
        tripHeight: tripBox && tripBox.height > 0 ? tripBox.height + 8 : 0,
      })
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(shell)
    // The Trip panel comes and goes and grows with its one warning, so the
    // controls over the map are watched too.
    if (topControlsRef.current) ro.observe(topControlsRef.current)
    return () => ro.disconnect()
  }, [mobileResults])
  // During a trip the sheet stops under the Trip panel, so the panel stays in
  // sight however far the list is pulled up.
  const sheetTopInset = trip ? Math.max(shellBox.pillBottom, shellBox.tripBottom) : shellBox.pillBottom
  const heights = useMemo(
    () => sheetHeights(shellBox.height || window.innerHeight, sheetTopInset + 8),
    [shellBox.height, sheetTopInset],
  )

  // Bring an opened card into view, whichever way it was opened. On a phone it
  // goes to the top of the sheet; in the desktop rail it moves only if a pin
  // tap opened a card that is out of sight. Only the list itself scrolls:
  // scrollIntoView would also scroll every scrollable ancestor.
  useEffect(() => {
    const list = mobileResults ? sheetScrollRef.current : isMobile ? null : railScrollRef.current
    if (!selected || !list) return
    const card = Array.from(list.querySelectorAll<HTMLElement>('[data-entry-id]')).find(
      (el) => el.dataset.entryId === selected,
    )
    if (!card) return
    const listBox = list.getBoundingClientRect()
    const cardBox = card.getBoundingClientRect()
    if (!mobileResults && cardBox.top >= listBox.top && cardBox.bottom <= listBox.bottom) return
    const top = list.scrollTop + cardBox.top - listBox.top - 4
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    list.scrollTo?.({ top: Math.max(0, top), behavior: reduce ? 'auto' : 'smooth' })
  }, [mobileResults, isMobile, selected])

  // The phone's kaya signboard: the name, the coffee link and the search.
  // With results on screen it also opens over the map as "search again".
  const renderHeaderContent = (onClose?: () => void) => (
    <div className="mx-auto w-full max-w-screen-2xl px-4 pt-[max(0.75rem,env(safe-area-inset-top))] pb-3">
      <div className="flex items-center justify-between gap-3 pb-3">
        <div className="flex items-center gap-2.5">
          {/* The phone carries the name and nothing else: no tile, no
              second line under it. */}
          <h1 className="font-display text-xl font-extrabold tracking-tight">EhParkLeh</h1>
        </div>
        <div className="flex items-center gap-1">
          <a
            href="https://buymeacoffee.com/zhehang"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex min-h-11 items-center gap-1.5 rounded-full border-[1.5px] border-brand-bar-foreground/25 bg-brand-bar-foreground/10 px-3 py-1.5 text-xs font-bold text-brand-bar-foreground transition-colors hover:bg-brand-bar-foreground/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-panel"
          >
            <Coffee className="size-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">Buy me a coffee</span>
            <span className="sm:hidden">Coffee</span>
          </a>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="Back to results"
              className="inline-flex size-11 items-center justify-center rounded-full text-brand-bar-foreground transition-colors hover:bg-brand-bar-foreground/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-panel"
            >
              <X className="size-5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      <SearchBar
        apiBase={API_BASE}
        loading={loading}
        onSubmit={handleSubmit}
        onPickSuggestion={handlePickSuggestion}
        onNearMe={handleNearMe}
        recents={recents}
        onPickRecent={handlePickRecent}
        onClearRecents={clearRecents}
        autoFocus={onClose !== undefined}
      />
    </div>
  )

  const renderTripPanel = (variant: 'float' | 'rail' | 'plain') =>
    trip && (
      <TripPanel
        trip={trip}
        now={tripControls.now}
        onEnd={tripControls.end}
        onSwitch={tripControls.switchToOffer}
        onDismiss={tripControls.dismissOffer}
        push={{
          status: tripControls.push.status,
          onEnable: () => void tripControls.push.enable(),
          directionsPrompt: tripControls.push.directionsPrompt,
          onDirections: tripControls.push.clearDirectionsPrompt,
        }}
        variant={variant}
      />
    )

  const renderFirstGoCard = () =>
    firstGoCard && (
      <TripPushSheet card={firstGoCard} onEnable={tripControls.push.enable} onClose={() => setFirstGoCard(null)} />
    )

  // What is nearby: the loading board, the offline board, the empty states and
  // the cards. Shared by the desktop rail and the phone's sheet.
  const renderNearbyBody = (mobile: boolean) => (
    <>
      {loading && (
        <>
          <p
            className="text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase"
            role="status"
            aria-live="polite"
          >
            {slowLoad
              ? 'Live parking data is taking longer than usual…'
              : preserveResultsWhileLoading
                ? 'Refreshing saved spots…'
                : 'Finding spots…'}
          </p>
          {!preserveResultsWhileLoading &&
            [0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-28 w-full rounded-lg" />
            ))}
        </>
      )}

      {/* The offline board, per Offline.dc.html: it owns the moment
          where an app is most tempted to pass an old count off as a
          live one. */}
      {showingStaleCounts && (
        <StaleNotice
          lastSeenAt={dataAsOf}
          onRetry={retryLastSearch}
          retrying={loading}
        />
      )}

      {!mobile && (!loading || preserveResultsWhileLoading) && totalNearby > 0 && (
        <div className="flex items-center justify-between gap-2 px-0.5 pt-1">
          {/* Chrome carries `text-transform` into the accessibility tree,
              so the board eyebrow would be announced shouted, with its
              plural split across two text nodes. The live region carries
              a plain sentence instead and the eyebrow is decoration. */}
          <p className="sr-only" aria-live="polite">
            {totalNearby} {totalNearby === 1 ? 'spot' : 'spots'} nearby, sorted by{' '}
            {SORT_EYEBROW[sort]}
          </p>
          <p
            aria-hidden="true"
            className="text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase"
          >
            <span className="font-data tabular-nums">{totalNearby}</span>{' '}
            spot{totalNearby === 1 ? '' : 's'} · {SORT_EYEBROW[sort]}
          </p>
          {/* As on the phone: the eyebrow names the order in force, so the
              control reads just "Sort", a native select laid invisibly over
              the word. */}
          <label className="relative -mr-1 inline-flex min-h-10 shrink-0 items-center gap-0.5 rounded-md px-2 text-sm font-extrabold text-link focus-within:ring-2 focus-within:ring-ring">
            Sort
            <ChevronDown className="size-4" aria-hidden="true" />
            <select
              aria-label="Sort"
              value={sort}
              onChange={(e) => setSortChoice(e.target.value as SortKey)}
              className="absolute inset-0 cursor-pointer opacity-0"
            >
              <option value="best">Best bet first</option>
              <option value="distance">Nearest first</option>
              <option value="availability">Most lots first</option>
              <option value="price">Cheapest first</option>
            </select>
          </label>
        </div>
      )}

      {/* Never searched yet: the welcome prompt. */}
      {!loading && !searched && totalNearby === 0 && !error && (
        <div data-empty-state="" className="flex flex-col items-center gap-4 px-6 py-16 text-center">
          <SignTile />
          <p className="font-display text-xl font-extrabold text-ink">
            Where to, boss?
          </p>
          <p className="max-w-[290px] text-sm leading-relaxed text-slate-body">
            Search a place or tap Near me to see live carpark availability around you.
          </p>
        </div>
      )}

      {/* Searched, but nothing matched: a neutral empty state, not an error. */}
      {!loading && searched && totalNearby === 0 && !error && (
        <div data-empty-state="" className="flex flex-col items-center gap-4 px-6 py-16 text-center">
          <SignTile />
          <p className="font-display text-xl font-extrabold text-ink">
            No public carpark here leh
          </p>
          {/* The restricted-land explanation is written as a condition,
              not an assertion: army camps, bases and prisons are filtered
              server-side and the app is not told that it happened, so
              "this area is restricted" is something we cannot honestly
              claim from here. */}
          <p className="max-w-[290px] text-sm leading-relaxed text-slate-body">
            Nothing public within {fmtRadius(radius)}. If this is an army camp, a base or a
            prison, that is on purpose — we leave out parking you cannot drive into.
            {anyFilterActive ? ' Otherwise, clear your filters or search wider.' : ' Otherwise, try searching wider.'}
          </p>
          <div className="mt-1 flex flex-wrap items-center justify-center gap-2">
            {radius < MAX_RADIUS && (
              <button
                type="button"
                onClick={() => handleRadius(MAX_RADIUS)}
                className="inline-flex min-h-[50px] items-center gap-2 rounded-lg bg-primary px-5 font-display text-base font-extrabold text-primary-foreground transition-colors hover:bg-kaya-dark focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                Show nearest
                <ArrowRight className="size-4" aria-hidden="true" />
              </button>
            )}
            {anyFilterActive && (
              <button
                type="button"
                onClick={resetFilters}
                className="inline-flex min-h-[50px] items-center rounded-lg border-2 border-primary px-5 font-display text-base font-extrabold text-link transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                Clear filters
              </button>
            )}
          </div>
        </div>
      )}

      {/* One card on every width: the phone's, with its tagged count. */}
      {(!loading || preserveResultsWhileLoading) &&
        sortedParking.map((entry) => (
          <MobileCarparkCard
            key={entry.id}
            entry={entry}
            selected={selected === entry.id}
            onSelect={handleSelectEntry}
            isFavourite={isSaved(entry.id)}
            onToggleFavourite={handleToggleSaved}
            availabilityFreshness={feedFreshness.availability}
            evFreshness={feedFreshness.ev}
            stale={showingStaleCounts}
            onGo={handleGo}
          />
        ))}

      {showingStaleCounts && <StaleFootnote />}
    </>
  )

  if (mobileResults) {
    const showingNearbyCount = (!loading || preserveResultsWhileLoading) && totalNearby > 0
    return (
      <>
        {booting && <SplashScreen />}
        {renderFirstGoCard()}
        <div ref={shellRef} className="mobile-shell relative overflow-hidden bg-background">
          {/* The results screen has no visible title bar any more: the pill
              is the header. The name stays for screen readers. */}
          {!searchOpen && <h1 className="sr-only">EhParkLeh</h1>}

          {/* The map fills what the sheet leaves, so framing, the pins and the
              map credits all stay in the part a driver can see. With the list
              pulled all the way up the map is covered anyway, so it keeps its
              half-way size rather than shrinking to a strip under the pill. */}
          <section
            aria-label="Map of nearby carparks"
            className="mobile-map absolute inset-x-0 top-0"
            style={{ bottom: Math.max(0, heights[sheetSnap === 'full' ? 'half' : sheetSnap] - 20) }}
          >
            <Suspense fallback={<MapFallback />}>
              <Map
                center={center}
                carparks={carparks}
                osmParking={visibleOsm}
                ranks={mapRanks}
                selected={selected}
                onSelect={handleMapSelect}
                userLocation={userLocation}
                visible
                availabilityFreshness={feedFreshness.availability}
                // The Trip panel is left out: framing the pins below it, and
                // below its warning, would zoom the map out to the island.
                fitPaddingTop={shellBox.controlsBottom - shellBox.tripHeight}
                observeResize
                compactCredits
              />
            </Suspense>
          </section>

          {/* Floating over the map: the search pill, then the chip row. */}
          <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex flex-col gap-2 pt-[max(0.75rem,env(safe-area-inset-top))]">
            <div ref={topControlsRef} className="flex flex-col gap-2">
              <div
                ref={pillRef}
                className="pointer-events-auto mx-3.5 flex h-[52px] items-center gap-1 rounded-full bg-card pr-1.5 shadow-[0_2px_10px_rgba(0,0,0,0.18)]"
              >
                <button
                  type="button"
                  onClick={() => setSearchOpen(true)}
                  aria-label={`Search again. Showing ${placeLabel ?? 'this area'}, within ${fmtRadius(radius)}`}
                  className="flex min-h-11 min-w-0 flex-1 items-center gap-2.5 self-stretch rounded-full pl-4 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <ArrowLeft className="size-[18px] shrink-0 text-ink" aria-hidden="true" />
                  <span className="min-w-0 truncate text-[17px] font-bold text-ink">
                    {placeLabel ?? 'This area'}{' '}
                    <span className="text-sm font-semibold text-slate-body">
                      · <span className="font-data tabular-nums">{fmtRadius(radius)}</span>
                    </span>
                  </span>
                </button>
                <FiltersButton
                  count={hiddenFilterCount(filterState)}
                  onClick={() => setFiltersOpen(true)}
                />
              </div>
              {trip && (
                <div ref={tripBoxRef} className="pointer-events-auto mx-3.5">
                  {renderTripPanel('float')}
                </div>
              )}
              <MobileFilterChips filters={filterState} handlers={filterHandlers} />
            </div>

            {(!online && !showingStaleCounts) || error ? (
              <div className="pointer-events-auto mx-3.5 flex flex-col gap-1.5">
                {!online && !showingStaleCounts && (
                  <div
                    className="flex items-center gap-2 rounded-xl bg-card px-3 py-2 text-[13px] font-semibold text-panel-ink shadow-sm"
                    role="status"
                  >
                    <WifiOff className="size-4 shrink-0" aria-hidden="true" />
                    You're offline: showing your last results.
                  </div>
                )}
                {error && (
                  <div
                    className="flex items-center gap-2 rounded-xl bg-card px-3 py-2 text-[13px] font-semibold text-destructive shadow-sm"
                    role="alert"
                  >
                    <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
                    {error}
                  </div>
                )}
              </div>
            ) : null}
          </div>

          <ResultsSheet
            snap={sheetSnap}
            onSnapChange={setSheetSnap}
            heights={heights}
            scrollRef={sheetScrollRef}
            label={showingSaved ? 'Saved carparks' : 'Carpark list'}
            header={
              <div className="flex min-h-11 items-center justify-between gap-2 pb-1.5">
                {showingSaved ? (
                  <p className="text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
                    Saved ones
                  </p>
                ) : (
                  <>
                    {showingNearbyCount && (
                      <p className="sr-only" aria-live="polite">
                        {totalNearby} {totalNearby === 1 ? 'spot' : 'spots'} nearby, sorted by{' '}
                        {SORT_EYEBROW[sort]}
                      </p>
                    )}
                    <p
                      aria-hidden="true"
                      className="min-w-0 truncate text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase"
                    >
                      {showingNearbyCount ? (
                        <>
                          <span className="font-data tabular-nums">{totalNearby}</span>{' '}
                          spot{totalNearby === 1 ? '' : 's'} · {SORT_EYEBROW[sort]}
                        </>
                      ) : (
                        'Nearby'
                      )}
                    </p>
                  </>
                )}
                <div className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setView(showingSaved ? 'list' : 'saved')}
                    aria-pressed={showingSaved}
                    className={cn(
                      'inline-flex min-h-11 items-center gap-1 rounded-md px-2 text-sm font-bold transition-colors',
                      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                      showingSaved ? 'text-link' : 'text-panel-ink hover:text-foreground',
                    )}
                  >
                    <Star className={cn('size-4', saved.length > 0 && 'fill-current')} aria-hidden="true" />
                    Saved{saved.length > 0 ? ` · ${saved.length}` : ''}
                  </button>
                  {!showingSaved && (
                    // The eyebrow already names the order in force, so the
                    // control reads just "Sort": a native select laid
                    // invisibly over the word keeps the phone's own picker.
                    <label className="relative inline-flex min-h-11 items-center gap-0.5 rounded-md px-2 text-sm font-bold text-link focus-within:ring-2 focus-within:ring-ring">
                      Sort
                      <ChevronDown className="size-4" aria-hidden="true" />
                      <select
                        aria-label="Sort"
                        value={sort}
                        onChange={(e) => setSortChoice(e.target.value as SortKey)}
                        className="absolute inset-0 cursor-pointer opacity-0"
                      >
                        <option value="best">Best bet first</option>
                        <option value="distance">Nearest first</option>
                        <option value="availability">Most lots first</option>
                        <option value="price">Cheapest first</option>
                      </select>
                    </label>
                  )}
                </div>
              </div>
            }
          >
            <div className="flex flex-col gap-2 px-3.5 pt-0.5 pb-[max(1rem,env(safe-area-inset-bottom))]">
              {showingSaved ? (
                <SavedList
                  saved={saved}
                  liveCounts={liveCounts}
                  freshness={feedFreshness.availability}
                  dataAsOf={dataAsOf}
                  selectedId={selected}
                  onSelect={handleSelectEntry}
                  onUnsave={unsave}
                />
              ) : (
                <>
                  {filterLabel && (
                    <div className="flex items-center justify-between gap-3">
                      <p className="min-w-0 truncate text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
                        Showing {filterLabel} only
                      </p>
                      <button
                        type="button"
                        onClick={resetFilters}
                        className="-my-1 -mr-2 inline-flex min-h-11 shrink-0 items-center gap-1 rounded-md px-2 text-xs font-extrabold text-bakkwa transition-colors hover:bg-bakkwa/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        Clear <span aria-hidden="true">×</span>
                      </button>
                    </div>
                  )}
                  <InstallPrompt
                    once
                    shownBefore={installShownBefore}
                    className="rounded-xl border-[1.5px] px-3"
                  />
                  {searched && osmUnavailable && (
                    <p className="flex items-center gap-2 rounded-xl bg-panel/70 px-3 py-2 text-xs font-semibold text-muted-foreground" role="status">
                      <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
                      Some map parking spots could not be loaded. Main carpark results are still available.
                    </p>
                  )}
                  {renderNearbyBody(true)}
                </>
              )}
            </div>
          </ResultsSheet>

          {/* "Search again": the signboard opens over the map. */}
          {searchOpen && (
            <div className="absolute inset-x-0 top-0 z-30 bg-brand-bar text-brand-bar-foreground shadow-md">
              {renderHeaderContent(() => setSearchOpen(false))}
            </div>
          )}

          <FiltersDialog
            open={filtersOpen}
            onClose={closeFilters}
            filters={filterState}
            handlers={filterHandlers}
            anyFilterActive={anyFilterActive}
            onClear={resetFilters}
          />
        </div>
      </>
    )
  }

  const savedLabel = `Saved${saved.length > 0 ? ` · ${saved.length}` : ''}`

  // A phone before its first search: the kaya signboard and the column under
  // it. Once a place is on screen the phone moves to the map-first layout
  // above.
  if (isMobile) {
    return (
      <>
        {booting && <SplashScreen />}
        {renderFirstGoCard()}
        <div className="flex h-full flex-col bg-background">
          <header className="z-20 shrink-0 bg-brand-bar text-brand-bar-foreground shadow-md">
            {renderHeaderContent()}
          </header>

          {!online && !showingStaleCounts && (
            <div className="shrink-0 bg-kopi/15 px-4 py-2" role="status">
              <div className="mx-auto flex w-full max-w-screen-2xl items-center gap-2 text-sm font-semibold text-panel-ink">
                <WifiOff className="size-4 shrink-0" aria-hidden="true" />
                You're offline: showing your last results.
              </div>
            </div>
          )}
          {error && (
            <div className="shrink-0 bg-destructive/10 px-4 py-2" role="alert">
              <div className="mx-auto flex w-full max-w-screen-2xl items-center gap-2 text-sm font-semibold text-destructive">
                <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
                {error}
              </div>
            </div>
          )}
          {searched && osmUnavailable && (
            <div className="shrink-0 bg-panel/70 px-4 py-2" role="status">
              <div className="mx-auto flex w-full max-w-screen-2xl items-center gap-2 text-sm font-semibold text-muted-foreground">
                <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
                Some map parking spots could not be loaded. Main carpark results are still available.
              </div>
            </div>
          )}

          {trip && <div className="shrink-0 px-4 pt-3">{renderTripPanel('plain')}</div>}

          <InstallPrompt once shownBefore={installShownBefore} />

          {/* What is nearby or what is saved, once anything is saved. */}
          <div className={cn('shrink-0 gap-1 border-b border-hairline px-4 py-2', saved.length > 0 ? 'flex' : 'hidden')}>
            {([
              { key: 'list', label: 'Nearby' },
              // "Saved ones", as the artboard heads the screen — and distinct
              // from the "Saved" a card's freshness badge wears, which is
              // about a lot count, not about keeping a carpark.
              { key: 'saved', label: `Saved ones${saved.length > 0 ? ` · ${saved.length}` : ''}` },
            ] as const).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setView(tab.key)}
                aria-pressed={showingSaved === (tab.key === 'saved')}
                className={cn(
                  'inline-flex min-h-11 flex-1 items-center justify-center gap-1.5 rounded-md text-sm font-extrabold transition-colors',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                  showingSaved === (tab.key === 'saved')
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-panel text-panel-ink hover:text-foreground',
                )}
              >
                {tab.key === 'saved' && (
                  <Star className={cn('size-4', saved.length > 0 && 'fill-current')} aria-hidden="true" />
                )}
                {tab.label}
              </button>
            ))}
          </div>

          <section
            aria-label={showingSaved ? 'Saved carparks' : 'Carpark list'}
            className="flex min-h-0 w-full flex-1 flex-col overflow-y-auto overscroll-contain bg-background"
          >
            <div className="mx-auto flex w-full max-w-screen-2xl flex-col gap-2.5 p-4">
              {showingSaved ? (
                <SavedList
                  saved={saved}
                  liveCounts={liveCounts}
                  freshness={feedFreshness.availability}
                  dataAsOf={dataAsOf}
                  selectedId={selected}
                  onSelect={handleSelectEntry}
                  onUnsave={unsave}
                />
              ) : (
                renderNearbyBody(true)
              )}
            </div>
          </section>
        </div>
      </>
    )
  }

  // Desktop: a full-width map with the rail floating over its left side as
  // liquid glass (cream by day, smoked at night, a solid panel wherever
  // translucency is unwanted or unsupported; see .glass-rail in index.css).
  return (
    <>
      {booting && <SplashScreen />}
      {renderFirstGoCard()}
      <div className="desktop-shell relative h-full overflow-hidden bg-map-bg">
        <section aria-label="Map of nearby carparks" className="absolute inset-0 isolate">
          {center ? (
            <>
              <MapLegend />
              <Suspense fallback={<MapFallback />}>
                <Map
                  center={center}
                  carparks={carparks}
                  osmParking={visibleOsm}
                  ranks={mapRanks}
                  selected={selected}
                  onSelect={setSelected}
                  userLocation={userLocation}
                  visible
                  availabilityFreshness={feedFreshness.availability}
                  fitPaddingLeft={RAIL_CLEARANCE}
                />
              </Suspense>
            </>
          ) : (
            <div
              className="flex h-full flex-col items-center justify-center gap-4 bg-panel/40 px-6 text-center"
              style={{ paddingLeft: RAIL_CLEARANCE }}
            >
              <SignTile />
              <div>
                <p className="font-display text-xl font-extrabold text-ink">Eh, park already?</p>
                <p className="mt-1 text-sm text-slate-body">Search a place to start.</p>
              </div>
            </div>
          )}
        </section>

        <div
          data-rail=""
          className="glass-rail absolute top-4 bottom-4 left-4 z-10 flex w-[400px] max-w-[calc(100%-2rem)] flex-col overflow-hidden rounded-[26px] px-3.5"
        >
          <header className="flex h-[60px] shrink-0 items-center justify-between gap-3">
            <h1 className="flex items-center">
              <BrandLockup />
              <span className="sr-only">EhParkLeh</span>
            </h1>
            <button
              type="button"
              onClick={() => setView(showingSaved ? 'list' : 'saved')}
              aria-pressed={showingSaved}
              className={cn(
                'inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full px-3 text-[13px] font-extrabold transition-colors',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                showingSaved
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-panel text-panel-ink hover:text-foreground',
              )}
            >
              <Star className={cn('size-[15px]', saved.length > 0 && 'fill-current')} aria-hidden="true" />
              {savedLabel}
            </button>
          </header>

          <SearchBar
            variant="pill"
            apiBase={API_BASE}
            loading={loading}
            onSubmit={handleSubmit}
            onPickSuggestion={handlePickSuggestion}
            onNearMe={handleNearMe}
            recents={recents}
            onPickRecent={handlePickRecent}
            onClearRecents={clearRecents}
            trailing={
              <FiltersButton count={hiddenFilterCount(filterState)} onClick={() => setFiltersOpen(true)} />
            }
          />

          {/* One chip row that wraps rather than scrolling sideways, and what
              is in force with the one-tap way out. */}
          {!showingSaved && center !== null && (
            <div className="shrink-0 pt-3.5">
              <MobileFilterChips layout="rail" filters={filterState} handlers={filterHandlers} />
              {filterLabel && (
                <div className="flex items-center justify-between gap-3 pt-2">
                  <p className="min-w-0 truncate text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
                    Showing {filterLabel} only
                  </p>
                  <button
                    type="button"
                    onClick={resetFilters}
                    className="-my-1 -mr-2 inline-flex min-h-10 shrink-0 items-center gap-1 rounded-md px-2 text-xs font-extrabold text-bakkwa transition-colors hover:bg-bakkwa/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    Clear <span aria-hidden="true">×</span>
                  </button>
                </div>
              )}
            </div>
          )}

          {trip && <div className="shrink-0 pt-3">{renderTripPanel('rail')}</div>}

          {/* Offline, a failed search, a missing map layer: each a glass card
              in the rail rather than a band across it. The out-of-date notice
              lives on the counts instead (each is tagged LIVE, RECENT or
              SAVED), as on the phone. */}
          {(!online && !showingStaleCounts) || error || (searched && osmUnavailable) ? (
            <div className="flex shrink-0 flex-col gap-1.5 pt-3">
              {!online && !showingStaleCounts && (
                <div
                  className="rail-card flex items-center gap-2 rounded-2xl border-[1.5px] border-hairline bg-card px-3 py-2.5 text-[13px] font-semibold text-panel-ink"
                  role="status"
                >
                  <WifiOff className="size-4 shrink-0" aria-hidden="true" />
                  You're offline: showing your last results.
                </div>
              )}
              {error && (
                <div
                  className="rail-card flex items-center gap-2 rounded-2xl border-[1.5px] border-hairline bg-card px-3 py-2.5 text-[13px] font-semibold text-destructive"
                  role="alert"
                >
                  <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
                  {error}
                </div>
              )}
              {searched && osmUnavailable && (
                <div
                  className="rail-card flex items-center gap-2 rounded-2xl border-[1.5px] border-hairline bg-card px-3 py-2.5 text-xs font-semibold text-muted-foreground"
                  role="status"
                >
                  <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
                  Some map parking spots could not be loaded. Main carpark results are still available.
                </div>
              )}
            </div>
          ) : null}

          <section
            ref={railScrollRef}
            aria-label={showingSaved ? 'Saved carparks' : 'Carpark list'}
            className="-mx-3.5 min-h-0 flex-1 overflow-y-auto overscroll-contain px-3.5"
          >
            <div className="flex flex-col gap-2.5 pt-2 pb-3">
              {showingSaved ? (
                <SavedList
                  saved={saved}
                  liveCounts={liveCounts}
                  freshness={feedFreshness.availability}
                  dataAsOf={dataAsOf}
                  selectedId={selected}
                  onSelect={handleSelectEntry}
                  onUnsave={unsave}
                />
              ) : (
                renderNearbyBody(false)
              )}
            </div>
          </section>

          <footer className="flex h-11 shrink-0 items-center gap-2 border-t border-hairline">
            <InstallLink />
            <a
              href="https://buymeacoffee.com/zhehang"
              target="_blank"
              rel="noopener noreferrer"
              className="ml-auto inline-flex min-h-10 items-center gap-1.5 rounded-md px-1 text-xs font-semibold text-slate-body transition-colors hover:text-link focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <Coffee className="size-3.5" aria-hidden="true" />
              Buy me a coffee
            </a>
          </footer>
        </div>

        <FiltersDialog
          open={filtersOpen}
          onClose={closeFilters}
          filters={filterState}
          handlers={filterHandlers}
          anyFilterActive={anyFilterActive}
          onClear={resetFilters}
        />
      </div>
    </>
  )
}
