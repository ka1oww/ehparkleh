import { cn } from '@/lib/utils'
import { formatForecastTime, readForecast } from '@/forecast'
import type { CarparkForecast } from '@/types'

// The forecast gets its own line on a card, always tagged FORECAST, so it can
// never be mistaken for the live count beside it. With no forecast from the
// API, or one that is malformed or already past, the line is not rendered at
// all: no placeholder, no dash, no guess.
export function ForecastLine({
  forecast,
  now,
  className,
}: {
  forecast: CarparkForecast | null | undefined
  now?: number
  className?: string
}) {
  const reading = readForecast(forecast, now)
  if (!reading) return null
  const time = formatForecastTime(reading.at)
  return (
    <p
      data-forecast-line=""
      className={cn('flex flex-wrap items-center gap-x-1.5 text-[13px] font-bold text-panel-ink', className)}
    >
      <span className="sr-only">Forecast: </span>
      <span>
        About <span className="font-data tabular-nums">{reading.lots}</span> at {time}
      </span>
      <span
        aria-hidden="true"
        className="font-data rounded-[5px] bg-panel px-1.5 py-px text-[10px] font-bold tracking-[0.08em] text-panel-ink"
      >
        FORECAST
      </span>
    </p>
  )
}
