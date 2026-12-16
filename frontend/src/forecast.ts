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
