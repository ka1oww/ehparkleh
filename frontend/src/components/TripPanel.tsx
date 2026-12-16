import { ArrowRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { LedTile } from '@/components/MobileCarparkCard'
import { formatForecastTime } from '@/forecast'
import {
  directionsHref,
  readingIsLive,
  tripEndsAt,
  tripForecast,
  tripOutlook,
  type Outlook,
  type Trip,
} from '@/trip'

// The Trip panel: one compact card for the carpark a driver is heading to.
// The live count on the gantry tile, the forecast for the arrival time, and a
// stripe that is green, amber or red as that forecast falls. Glance-only: it
// asks nothing of the driver, makes no sound, and offers one alternative per
// trip at most, only when the carpark is forecast to be nearly full.
//
// Where there is no forecast (not an HDB carpark, no live count, or the
// arrival time is past), the panel shows the live count alone, uncoloured.

const OUTLOOK_WORD: Record<Outlook, string> = {
  good: 'Looking good',
  filling: 'Filling up',
  full: 'Nearly full',
}

const OUTLOOK_STRIPE: Record<Outlook, string> = {
  good: 'bg-avail-free',
  filling: 'bg-avail-some',
  full: 'bg-avail-full',
}

const OUTLOOK_TEXT: Record<Outlook, string> = {
  good: 'text-avail-free',
  filling: 'text-avail-some',
  full: 'text-avail-full',
}

function fmtDistance(m: number): string {
  return m >= 1000
    ? `${new Intl.NumberFormat('en-SG', { maximumFractionDigits: 1 }).format(m / 1000)} km`
    : `${Math.round(m)} m`
}

interface Props {
  trip: Trip
  now: number
  onEnd: () => void
  onSwitch: () => void
  onDismiss: () => void
  /** 'float' over the phone's map, 'rail' in the desktop glass rail, 'plain' in a column. */
  variant?: 'float' | 'rail' | 'plain'
  className?: string
}

export function TripPanel({ trip, now, onEnd, onSwitch, onDismiss, variant = 'plain', className }: Props) {
  const reading = trip.reading
  const forecast = tripForecast(trip, now)
  const outlook = tripOutlook(trip, now)
  const arrived = now >= trip.arrive
  const arrive = formatForecastTime(trip.arrive)
  const offer = trip.warning

  return (
    <section
      aria-label={`Trip to ${trip.carpark.title}`}
      data-trip-panel=""
      data-outlook={outlook ?? 'none'}
      className={cn(
        'relative overflow-hidden rounded-2xl border-[1.5px] bg-card',
        variant === 'float' && 'border-transparent shadow-[0_2px_10px_rgba(0,0,0,0.18)]',
        variant === 'rail' && 'rail-card border-hairline',
        variant === 'plain' && 'border-hairline shadow-sm',
        className,
      )}
    >
      <span
        aria-hidden="true"
        data-trip-stripe=""
        className={cn('absolute inset-y-0 left-0 w-[5px]', outlook ? OUTLOOK_STRIPE[outlook] : 'bg-hairline')}
      />
      <div className="flex items-center gap-3 py-2.5 pr-2 pl-[15px]">
        <LedTile
          available={reading?.lots ?? null}
          total={reading?.total ?? null}
          freshness={readingIsLive(reading, now) ? 'fresh' : 'recent'}
          stale={false}
        />
        <div className="min-w-0 flex-1">
          <p className="truncate text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
            {/* Short enough to fit beside the tile on a phone: the time is the
                point of the line, so it must never be the part cut off. */}
            {arrived ? <>Trip ends {formatForecastTime(tripEndsAt(trip))}</> : <>Arriving about {arrive}</>}
          </p>
          <p className="truncate text-[15px] leading-snug font-extrabold text-ink">{trip.carpark.title}</p>
          {outlook && forecast && (
            <p data-trip-outlook="" className="flex flex-wrap items-center gap-x-1.5 text-[13px] font-bold">
              <span className={OUTLOOK_TEXT[outlook]}>{OUTLOOK_WORD[outlook]}</span>
              <span className="text-panel-ink">
                <span className="sr-only">, forecast </span>
                about <span className="font-data tabular-nums">{forecast.lots}</span> then
              </span>
              <span
                aria-hidden="true"
                className="font-data rounded-[5px] bg-panel px-1.5 py-px text-[10px] font-bold tracking-[0.08em] text-panel-ink"
              >
                FORECAST
              </span>
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={onEnd}
          aria-label={`End trip to ${trip.carpark.title}`}
          className="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-[12px] bg-panel px-3 font-display text-[15px] font-extrabold text-panel-ink transition-colors hover:bg-panel/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          End
        </button>
      </div>

      {offer && (
        <div
          data-trip-warning=""
          role="status"
          className="border-t border-hairline py-2.5 pr-2.5 pl-[15px]"
        >
          <p className="text-[13px] leading-snug font-extrabold text-avail-full">Likely full when you arrive</p>
          <p className="text-[13px] leading-snug text-slate-body">
            <span className="font-bold text-ink">{offer.title}</span> has{' '}
            <span className="font-data font-bold text-ink tabular-nums">{offer.lots}</span> lots now,{' '}
            <span className="font-data tabular-nums">{fmtDistance(offer.distanceM)}</span> away.
          </p>
          <div className="mt-2 flex items-center gap-2">
            <a
              href={directionsHref(offer, trip.nav)}
              target="_blank"
              rel="noopener noreferrer"
              onClick={onSwitch}
              aria-label={`Switch to ${offer.title} and get directions`}
              className="inline-flex min-h-11 items-center gap-1.5 rounded-[12px] bg-primary px-4 font-display text-[15px] font-extrabold text-primary-foreground transition-colors hover:bg-kaya-dark focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
            >
              Switch
              <ArrowRight className="size-4" aria-hidden="true" />
            </a>
            <button
              type="button"
              onClick={onDismiss}
              className="inline-flex min-h-11 items-center rounded-[12px] px-3 text-sm font-bold text-link transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              Keep going
            </button>
          </div>
        </div>
      )}
    </section>
  )
}
