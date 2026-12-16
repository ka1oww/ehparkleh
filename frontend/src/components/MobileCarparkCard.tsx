import { memo } from 'react'
import { Droplets, Info, Navigation2, Wallet } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { ErpStrip } from '@/components/GantryHero'
import { ForecastLine } from '@/components/ForecastLine'
import {
  CategoryPill,
  EvBadge,
  FreeSunPhPill,
  NavLink,
  NavigateCta,
  ShareButton,
  StarButton,
} from '@/components/CarparkCard'
import { getAvailability, lotsAvailableText } from '@/availability'
import { formatLotCount, isFullHouse, LED_TEXT } from '@/lots'
import { formatStaleCount } from '@/stale'
import { freeParkingHeadline, parseFreeParking } from '@/rules'
import { gmapsHref, wazeHref } from '@/navLinks'
import type { FeedFreshness } from '@/freshness'
import type { ParkingEntry } from '@/types'

// The phone's carpark card. The live count is the hero: a gantry-board number
// on the left, where the eye lands first, and the tag under it says how fresh
// that number is (LIVE, RECENT or SAVED), so the "may be out of date" notice
// lives on the number rather than in a band above the list. Price and distance
// share one line. Share, Waze and the star wait in the opened card.
//
// Desktop keeps CarparkCard; this one renders only at phone widths.

interface Props {
  entry: ParkingEntry
  selected: boolean
  onSelect: (id: string) => void
  isFavourite: boolean
  onToggleFavourite: (id: string) => void
  availabilityFreshness?: FeedFreshness
  evFreshness?: FeedFreshness
  /** The feed could not be reached: counts read `~060` and the tag SAVED. */
  stale?: boolean
}

function fmtDistance(m: number): string {
  return m >= 1000
    ? `${new Intl.NumberFormat('en-SG', { maximumFractionDigits: 1 }).format(m / 1000)} km`
    : `${m} m`
}

const FRESHNESS_TAG: Record<FeedFreshness, string> = {
  fresh: 'LIVE',
  recent: 'RECENT',
  saved: 'SAVED',
}

const FRESHNESS_WORDS: Record<FeedFreshness, string> = {
  fresh: 'live',
  recent: 'from a recent update, may be out of date',
  saved: 'saved count, may be out of date',
}

// The gantry-board tile. A carpark with no feed gets an unlit board reading
// `---` and NO DATA rather than a number we cannot back.
function LedTile({
  available,
  total,
  freshness,
  stale,
  large = false,
}: {
  available: number | null
  total: number | null
  freshness: FeedFreshness
  stale: boolean
  large?: boolean
}) {
  const a = getAvailability(available, total)
  const fresh: FeedFreshness = stale ? 'saved' : freshness
  const count = stale ? formatStaleCount(a.available) : formatLotCount(a.available)
  const tag =
    a.state === 'nodata'
      ? 'NO DATA'
      : large && a.total !== null
        ? `${FRESHNESS_TAG[fresh]} · OF ${a.total}`
        : FRESHNESS_TAG[fresh]
  const label =
    a.state === 'nodata'
      ? 'No live lot data'
      : `${lotsAvailableText(a)}, ${a.label}, ${FRESHNESS_WORDS[fresh]}`
  return (
    <div
      role="img"
      aria-label={label}
      data-led-tile=""
      className={cn(
        'flex shrink-0 flex-col items-center justify-center gap-1 rounded-[10px] bg-board px-1',
        large ? 'h-20 w-24' : 'h-[66px] w-[76px]',
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'font-data leading-none font-bold tabular-nums',
          a.state === 'nodata' ? 'text-[22px]' : count.length > 4 ? 'text-[22px]' : large ? 'text-[32px]' : 'text-[27px]',
          stale ? 'text-board-muted' : LED_TEXT[a.state],
        )}
      >
        {count}
      </span>
      <span aria-hidden="true" className="board-eyebrow text-center leading-tight">
        {tag}
      </span>
    </div>
  )
}

// The compact go-action. Opens Google Maps directions, like "Confirm ah"
// always did; the opened card carries the full "Confirm ah" button.
function GoLink({ lat, lon, title, muted }: { lat: number; lon: number; title: string; muted: boolean }) {
  return (
    <a
      href={gmapsHref(lat, lon)}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`Go to ${title} with Google Maps`}
      onClick={(e) => e.stopPropagation()}
      className={cn(
        'pointer-events-auto inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-[12px] px-3.5 font-display text-[15px] font-extrabold transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        muted
          ? 'bg-panel text-panel-ink hover:bg-panel/80'
          : 'bg-primary text-primary-foreground hover:bg-kaya-dark',
      )}
    >
      Go
    </a>
  )
}

function MobileCarparkCardImpl({
  entry,
  selected,
  onSelect,
  isFavourite,
  onToggleFavourite,
  availabilityFreshness = 'fresh',
  evFreshness = 'fresh',
  stale = false,
}: Props) {
  const title = entry.source === 'osm' ? entry.name : entry.address
  const available = entry.source === 'hdb' ? entry.lots_available : null
  const total = entry.source === 'hdb' ? entry.total_lots : null
  const full = entry.source === 'hdb' && isFullHouse(entry.lots_available)
  const noCount = available === null

  // Price and distance share one line, as the artboard draws it.
  const metaParts: string[] = [fmtDistance(entry.distance_m)]
  if (entry.source === 'hdb') {
    if (entry.rate.known) metaParts.push(entry.rate.summary)
  } else {
    if (entry.fee === 'no') metaParts.push('Free')
    if (entry.parking_type) metaParts.push(entry.parking_type)
  }

  const freeText = entry.source === 'hdb' ? parseFreeParking(entry.free_parking_info) : null
  const erpHeadline =
    selected && entry.source === 'hdb' ? freeParkingHeadline(entry.free_parking_info) : null

  return (
    <div
      data-entry-id={entry.id}
      className={cn(
        'group relative w-full scroll-mt-2 rounded-2xl border-[1.5px] bg-card p-2.5 text-left shadow-sm transition-colors',
        selected ? 'border-primary ring-1 ring-primary' : 'border-hairline',
      )}
    >
      {/* The stretched select button, as on the desktop card: the content
          layer lets taps fall through to it, and the real controls take their
          own. */}
      <button
        type="button"
        aria-pressed={selected}
        aria-label={selected ? `Close ${title}` : `Open ${title}`}
        onClick={() => onSelect(entry.id)}
        className="absolute inset-0 z-[1] cursor-pointer rounded-2xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
      />
      <div className={cn('pointer-events-none relative z-[2]', full && !selected && 'opacity-60')}>
        <div className="flex items-center gap-3">
          <LedTile
            available={available}
            total={total}
            freshness={availabilityFreshness}
            stale={stale}
            large={selected}
          />
          <div className="min-w-0 flex-1">
            <p
              className={cn(
                'text-[15px] leading-snug font-extrabold text-ink',
                selected ? 'break-words' : 'truncate',
              )}
            >
              {title}
            </p>
            <p className={cn('text-[13px] text-slate-body', !selected && 'truncate')}>
              <span className="font-data tabular-nums">{metaParts[0]}</span>
              {metaParts.slice(1).map((part) => (
                <span key={part}> · {part}</span>
              ))}
            </p>
            {entry.source === 'hdb' && <ForecastLine forecast={entry.forecast} className="mt-0.5" />}
            {noCount && !selected && (
              <p className="text-[13px] text-muted-foreground">No live count</p>
            )}
          </div>
          {!selected && (
            <GoLink lat={entry.lat} lon={entry.lon} title={title} muted={noCount || full} />
          )}
        </div>

        {selected && (
          <div className="mt-3 flex flex-col gap-2.5">
            {entry.source === 'hdb' && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-body">
                {entry.total_lots !== null && (
                  <span className="font-data tabular-nums">{entry.total_lots} lots</span>
                )}
                {entry.type && <span>{entry.type}</span>}
                {entry.category && <CategoryPill category={entry.category} />}
              </div>
            )}
            {noCount && (
              <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
                <Info className="size-3.5 shrink-0" aria-hidden="true" />
                No live count for this carpark
              </span>
            )}
            {entry.source === 'hdb' && (entry.ev || entry.carwash || !entry.rate.known) && (
              <div className="flex flex-wrap items-center gap-2">
                {entry.ev && (
                  <EvBadge
                    available={entry.ev_available}
                    total={entry.ev_total}
                    maxPowerKw={entry.ev_max_power_kw}
                    freshness={evFreshness}
                  />
                )}
                {entry.carwash && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-erp-chip px-2 py-0.5 text-xs font-semibold text-erp-chip-ink">
                    <Droplets className="size-3" aria-hidden="true" />
                    {entry.carwash_operator && entry.carwash_operator !== 'Self-service'
                      ? entry.carwash_operator
                      : 'Car wash'}
                  </span>
                )}
                {!entry.rate.known && (
                  <Badge variant="outline" className="gap-1 font-normal text-muted-foreground">
                    <Wallet className="size-3" aria-hidden="true" />
                    Rate unknown
                  </Badge>
                )}
              </div>
            )}
            {erpHeadline ? <ErpStrip text={erpHeadline} /> : freeText && <FreeSunPhPill text={freeText} />}

            <div className="flex items-center justify-end gap-1 border-t border-hairline pt-2.5">
              <StarButton active={isFavourite} onClick={() => onToggleFavourite(entry.id)} />
              <ShareButton name={title} lat={entry.lat} lon={entry.lon} />
              <NavLink href={wazeHref(entry.lat, entry.lon)} label="Waze" icon={Navigation2} />
              <NavigateCta lat={entry.lat} lon={entry.lon} />
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export const MobileCarparkCard = memo(MobileCarparkCardImpl)
