import { cn } from '@/lib/utils'

// Logo A, "Signboard P": the green parking-sign tile beside the name in
// Baloo 2, on one line. It replaces the navy E·P·L gantry board, its red
// triangles and its tagline.
//
// The tile is the favicon and app icon (public/favicon.svg, icons/pwa-*.png)
// drawn again in the page, from the same geometry, so the mark in a browser
// tab and the mark in the app are one shape. At night it lights up: the tile
// turns LED green with a dark P, the way the lot counts glow on the boards.
//
// Decorative: wherever it appears the name is also real text (the page's
// <h1>, the splash's line), so a label here would only make a screen reader
// say it twice.

export function SignP({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" aria-hidden="true" focusable="false" className={cn('shrink-0', className)}>
      <rect width="64" height="64" rx="15" fill="var(--brand-tile)" />
      <path
        d="M18 15.5A3.5 3.5 0 0 1 21.5 12L34 12A13 13 0 0 1 34 38L30 38L30 48.5A3.5 3.5 0 0 1 26.5 52L21.5 52A3.5 3.5 0 0 1 18 48.5Z"
        fill="var(--brand-tile-ink)"
      />
      <rect x="30" y="20" width="9" height="10" rx="4.5" fill="var(--brand-tile)" />
    </svg>
  )
}

const LOCKUP = {
  sm: { tile: 'size-7', word: 'text-[26px]', gap: 'gap-2' },
  lg: { tile: 'size-14', word: 'text-[44px]', gap: 'gap-3.5' },
} as const

export function BrandLockup({
  size = 'sm',
  className,
}: {
  size?: keyof typeof LOCKUP
  className?: string
}) {
  const s = LOCKUP[size]
  return (
    <span aria-hidden="true" data-brand-lockup="" className={cn('inline-flex items-center', s.gap, className)}>
      <SignP className={s.tile} />
      {/* Baloo sits high on its line; the nudge centres the cap height on
          the tile. */}
      <span className={cn('pt-[0.12em] font-display leading-none font-extrabold tracking-tight text-ink', s.word)}>
        Eh<span className="text-brand-accent">Park</span>Leh
      </span>
    </span>
  )
}

// The LED status chip: a green pill light and a mono line, the way a gantry
// board says it is still thinking. The splash wears it while the first search
// runs; the search panel wears the same one while suggestions are in flight,
// because it is the same statement: the app is checking, nothing is wrong.
export function CheckingLotsChip({
  label = 'checking lots…',
  className,
}: {
  label?: string
  className?: string
}) {
  return (
    <span
      className={cn(
        'font-data inline-flex items-center gap-2 rounded-full bg-muted px-4 py-2 text-[13px] font-bold text-ink',
        className,
      )}
    >
      <span className="led-dot-live size-2 shrink-0 rounded-full bg-led-free" aria-hidden="true" />
      {label}
    </span>
  )
}
