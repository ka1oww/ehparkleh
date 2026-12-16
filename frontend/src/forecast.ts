// The forecast slot on a carpark card.
//
// The app computes no forecast of its own. A card shows a forecast line only
// when the API supplies one, in the optional `forecast` field, and only when
// that field is well formed and still ahead of us. Anything else, including a
// missing field, renders nothing: a card never shows a guessed number, and a
// forecast is always tagged FORECAST so it cannot be read as a live count.

import type { CarparkForecast } from './types'

export interface ForecastReading {
  lots: number
  at: number
}

/** A forecast the card may show, or null when there is nothing to vouch for. */
export function readForecast(
  forecast: CarparkForecast | null | undefined,
  now: number = Date.now(),
): ForecastReading | null {
  if (!forecast || typeof forecast !== 'object') return null
  const lots = forecast.lots_available
  if (typeof lots !== 'number' || !Number.isInteger(lots) || lots < 0) return null
  const at = typeof forecast.at === 'string' ? Date.parse(forecast.at) : Number.NaN
  if (!Number.isFinite(at) || at <= now) return null
  return { lots, at }
}

const TIME = new Intl.DateTimeFormat('en-SG', {
  hour: 'numeric',
  minute: '2-digit',
  hour12: true,
  timeZone: 'Asia/Singapore',
})

/** "5.40pm", the way the boards write a time. Always Singapore time. */
export function formatForecastTime(at: number): string {
  const parts = TIME.formatToParts(new Date(at))
  const hour = parts.find((p) => p.type === 'hour')?.value ?? ''
  const minute = parts.find((p) => p.type === 'minute')?.value ?? ''
  const period = (parts.find((p) => p.type === 'dayPeriod')?.value ?? '').toLowerCase().replace(/\W/g, '')
  return `${hour}.${minute}${period}`
}

// ---------------------------------------------------------------------------
// Fetching
// ---------------------------------------------------------------------------

/** The backend answers for at most this many carparks per request. */
export const FORECAST_BATCH = 60
/**
 * A forecast that has not come back by now is not worth waiting for: the card
 * already shows the live count, and the line simply stays away.
 */
export const FORECAST_TIMEOUT_MS = 30_000

/** A carpark and when the driver would arrive there. */
export interface ForecastRequest {
  id: string
  arrive: number
}

/**
 * Ask /api/forecast for each carpark at its arrival time. Returns forecasts by
 * carpark id, holding only the ones the backend vouched for: any failed,
 * malformed or missing answer leaves that carpark out, so its card shows no
 * line. Never throws.
 */
export async function fetchForecasts(
  apiBase: string,
  requests: ForecastRequest[],
  signal?: AbortSignal,
): Promise<Record<string, CarparkForecast>> {
  const byArrival = new Map<number, string[]>()
  for (const r of requests) {
    const ids = byArrival.get(r.arrive) ?? []
    ids.push(r.id)
    byArrival.set(r.arrive, ids)
  }
  const batches: { arrive: number; ids: string[] }[] = []
  for (const [arrive, ids] of byArrival) {
    for (let i = 0; i < ids.length; i += FORECAST_BATCH) {
      batches.push({ arrive, ids: ids.slice(i, i + FORECAST_BATCH) })
    }
  }
  const results = await Promise.all(batches.map((b) => fetchBatch(apiBase, b.ids, b.arrive, signal)))
  return Object.assign({}, ...results)
}

async function fetchBatch(
  apiBase: string,
  ids: string[],
  arrive: number,
  signal?: AbortSignal,
): Promise<Record<string, CarparkForecast>> {
  const controller = new AbortController()
  const cancel = () => controller.abort()
  const timeout = setTimeout(cancel, FORECAST_TIMEOUT_MS)
  if (signal?.aborted) cancel()
  else signal?.addEventListener('abort', cancel, { once: true })
  try {
    const params = new URLSearchParams()
    for (const id of ids) params.append('carpark', id)
    params.set('arrive', new Date(arrive).toISOString())
    const response = await fetch(`${apiBase}/api/forecast?${params.toString()}`, {
      signal: controller.signal,
    })
    if (!response.ok) return {}
    return readForecastResponse(await response.json(), new Set(ids))
  } catch {
    return {}
  } finally {
    clearTimeout(timeout)
    signal?.removeEventListener('abort', cancel)
  }
}

/** The forecasts in an /api/forecast body, for the carparks asked about only. */
export function readForecastResponse(
  body: unknown,
  asked: Set<string>,
): Record<string, CarparkForecast> {
  const out: Record<string, CarparkForecast> = {}
  const items = (body as { forecasts?: unknown } | null)?.forecasts
  if (!Array.isArray(items)) return out
  for (const item of items) {
    if (!item || typeof item !== 'object') continue
    const { carpark, lots_available, at } = item as Record<string, unknown>
    if (typeof carpark !== 'string' || !asked.has(carpark)) continue
    if (typeof lots_available !== 'number' || typeof at !== 'string') continue
    out[carpark] = { lots_available, at }
  }
  return out
}
