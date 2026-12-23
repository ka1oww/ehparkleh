// Shared API types for the EhParkLeh frontend.
//
// These mirror the FastAPI/Pydantic response models in backend/main.py.
// Fields the backend marks Optional are `| null` (FastAPI serialises a missing
// optional as null), and a few legacy display fields the UI reads are typed as
// optional so behaviour stays identical during the TypeScript migration.

export interface LatLon {
  lat: number
  lon: number
}

/** /api/suggestions item. */
export interface Suggestion {
  address: string
  lat: number
  lon: number
}

/** /api/geocode result. */
export interface GeocodeResult {
  lat: number
  lon: number
  address: string
}

/** Resolved, plain-English-ish rate summary (backend ResolvedRate). */
export interface ResolvedRate {
  known: boolean
  summary: string
  first_hour: number | null
  /** Only a true half-hour price: "$0.32 per 15 min" is not one. */
  subsequent_half_hour: number | null
  /** With two weekday prices: the one in force now, in a few words, and what
   * its first hour costs. Null at a weekend or public holiday. */
  now?: string | null
  now_first_hour?: number | null
  weekday_raw: string | null
  saturday_raw: string | null
  sunday_ph_raw: string | null
  /** HDB lists no short-term parking here and there is no rate to show. */
  season_only?: boolean
  /** The year of a price known to be old. `summary` says it too. */
  as_of?: number | null
}

/**
 * A forecast lot count for a carpark at the driver's arrival time, from
 * /api/forecast (the median of the model's range). The card stays silent while
 * it is absent (see forecast.ts).
 */
export interface CarparkForecast {
  /** Lots expected to be free at `at`. */
  lots_available: number
  /** ISO 8601 time the forecast is for. */
  at: string
}

/** /api/carparks item (backend Carpark model). */
export interface Carpark {
  id: string
  name: string | null
  address: string
  lat: number
  lon: number
  distance_m: number
  lots_available: number | null
  total_lots: number | null
  type: string | null
  category: string | null
  rate: ResolvedRate
  free_parking_info: string | null
  sources: string[]
  // EV charging (LTA DataMall). ev_available is live (null when the feed is
  // down / no key); the rest is static from the enriched dataset.
  ev: boolean
  ev_total: number | null
  ev_available: number | null
  ev_operators: string[]
  ev_max_power_kw: number | null
  carwash: boolean
  carwash_operator: string | null
  /** Optional forecast, joined in by App from /api/forecast; absent when there is none. */
  forecast?: CarparkForecast | null
  // Legacy display fields read by the existing UI. Kept optional so behaviour
  // is preserved verbatim during the migration.
  cost_per_30min?: number
  free_parking?: boolean
  zone?: string
}

/** /api/parking/osm item (backend OsmParking model). */
export interface OsmParking {
  id: string
  name: string
  lat: number
  lon: number
  distance_m: number
  source: string
  fee: string | null
  parking_type: string | null
  capacity: string | null
}

/** Discriminated union used by the merged list rendering in App.
 * The `source` literal is the discriminant: 'hdb' for gov carparks, 'osm' for
 * OpenStreetMap parking. */
export type ParkingEntry =
  | (Carpark & { source: 'hdb' })
  | (OsmParking & { source: 'osm' })
