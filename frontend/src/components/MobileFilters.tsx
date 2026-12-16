import { useEffect, useRef } from 'react'
import { Check, Droplets, Gift, SlidersHorizontal, X, Zap } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Chip } from '@/components/FilterBar'
import { RadiusSelect } from '@/components/RadiusSelect'
import { CATEGORY_CHIPS, type FilterHandlers, type FilterState } from '@/filterState'

// The phone's filters. The five a driver reaches for most float over the map
// as one scrolling chip row; everything else (Street, Private, Free Sun & PH,
// Car wash, the radius) sits behind the Filters button, in a native <dialog>.

// A chip over the map: white on the map, kaya when on, as the artboard draws it.
// In the desktop rail the chips are glass instead (see .glass-rail .rail-chip).
type ChipLayout = 'float' | 'rail'

function FloatChip({
  active,
  onClick,
  layout,
  children,
}: {
  active: boolean
  onClick: () => void
  layout: ChipLayout
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cn(
        'inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 text-sm whitespace-nowrap transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
        layout === 'rail'
          ? 'rail-chip h-[38px] border-[1.5px] font-bold'
          : 'min-h-11 font-semibold shadow-[0_1px_5px_rgba(0,0,0,0.15)]',
        active
          ? 'border-primary bg-primary text-primary-foreground'
          : 'border-hairline bg-card text-ink hover:bg-secondary',
      )}
    >
      {children}
    </button>
  )
}

export function MobileFilterChips({
  filters,
  handlers,
  layout = 'float',
}: {
  filters: FilterState
  handlers: FilterHandlers
  /**
   * 'float': the phone's one sideways-scrolling row over the map. 'rail': the
   * desktop rail's row, which wraps instead of scrolling, so no chip is ever
   * cut off at the rail's edge.
   */
  layout?: ChipLayout
}) {
  return (
    <div
      role="group"
      aria-label="Quick filters"
      data-chip-layout={layout}
      className={cn(
        'pointer-events-auto flex items-center gap-2',
        layout === 'rail'
          ? 'flex-wrap'
          : 'no-scrollbar overflow-x-auto overscroll-x-contain px-3.5 py-1',
      )}
    >
      <FloatChip layout={layout} active={filters.category === null} onClick={() => handlers.onCategory(null)}>
        All
      </FloatChip>
      <FloatChip layout={layout} active={filters.category === 'HDB'} onClick={() => handlers.onCategory('HDB')}>
        HDB
      </FloatChip>
      <FloatChip layout={layout} active={filters.hasLots} onClick={() => handlers.onHasLots(!filters.hasLots)}>
        Has lots
      </FloatChip>
      <FloatChip layout={layout} active={filters.hasEv} onClick={() => handlers.onHasEv(!filters.hasEv)}>
        EV
      </FloatChip>
      <FloatChip layout={layout} active={filters.category === 'Mall'} onClick={() => handlers.onCategory('Mall')}>
        Malls
      </FloatChip>
    </div>
  )
}

export function FiltersButton({ count, onClick }: { count: number; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-haspopup="dialog"
      aria-label={count > 0 ? `Filters, ${count} more in use` : 'Filters'}
      className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-full bg-panel px-3 text-sm font-bold text-panel-ink transition-colors hover:bg-panel/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <SlidersHorizontal className="size-4" aria-hidden="true" />
      Filters
      {count > 0 && (
        <span aria-hidden="true" className="font-data rounded-full bg-primary px-1.5 text-[11px] leading-5 text-primary-foreground tabular-nums">
          {count}
        </span>
      )}
    </button>
  )
}

const HAS_CLOSEDBY = typeof HTMLDialogElement !== 'undefined' && 'closedBy' in HTMLDialogElement.prototype

export function FiltersDialog({
  open,
  onClose,
  filters,
  handlers,
  anyFilterActive,
  onClear,
}: {
  open: boolean
  onClose: () => void
  filters: FilterState
  handlers: FilterHandlers
  anyFilterActive: boolean
  onClear: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)

  // Drive the native dialog from React state. showModal() gives the inert page,
  // the focus handling, the backdrop, and Esc and back-gesture dismissal.
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal()
      else dialog.setAttribute('open', '')
    } else if (!open && dialog.open) {
      if (typeof dialog.close === 'function') dialog.close()
      else dialog.removeAttribute('open')
    }
  }, [open])

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    const onDialogClose = () => onClose()
    dialog.addEventListener('close', onDialogClose)
    // `closedby="any"` light-dismisses where it is supported; Safari lacks it,
    // so a press and release both outside the panel close it there.
    let pressedOutside = false
    const outside = (e: PointerEvent) => {
      const r = dialog.getBoundingClientRect()
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
    }
    const onDown = (e: PointerEvent) => {
      pressedOutside = outside(e)
    }
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && outside(e)) dialog.close?.()
    }
    if (!HAS_CLOSEDBY) {
      dialog.addEventListener('pointerdown', onDown)
      dialog.addEventListener('pointerup', onUp)
    }
    return () => {
      dialog.removeEventListener('close', onDialogClose)
      dialog.removeEventListener('pointerdown', onDown)
      dialog.removeEventListener('pointerup', onUp)
    }
  }, [onClose])

  return (
    <dialog
      ref={ref}
      // React passes the attribute through; browsers without it ignore it.
      {...{ closedby: 'any' }}
      aria-labelledby="filters-dialog-title"
      className="filters-dialog bg-background text-foreground"
    >
      <div className="flex items-center justify-between gap-3 pb-2">
        <h1 id="filters-dialog-title" className="font-display text-xl font-extrabold text-ink">
          Filters
        </h1>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close filters"
          className="inline-flex size-11 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X className="size-5" aria-hidden="true" />
        </button>
      </div>

      <p className="pt-2 pb-1.5 text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
        Carpark type
      </p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Carpark category">
        {CATEGORY_CHIPS.map((c) => (
          <Chip key={c.label} active={filters.category === c.value} onClick={() => handlers.onCategory(c.value)}>
            {c.label}
          </Chip>
        ))}
      </div>

      <p className="pt-4 pb-1.5 text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
        Only show
      </p>
      <div className="flex flex-wrap gap-2">
        <Chip active={filters.hasLots} onClick={() => handlers.onHasLots(!filters.hasLots)}>
          <Check className="size-3.5" aria-hidden="true" />
          Has lots
        </Chip>
        <Chip active={filters.hasEv} onClick={() => handlers.onHasEv(!filters.hasEv)}>
          <Zap className="size-3.5" aria-hidden="true" />
          EV charging
        </Chip>
        <Chip active={filters.freeSunPh} onClick={() => handlers.onFreeSunPh(!filters.freeSunPh)}>
          <Gift className="size-3.5" aria-hidden="true" />
          Free Sun &amp; PH
        </Chip>
        <Chip active={filters.hasCarwash} onClick={() => handlers.onHasCarwash(!filters.hasCarwash)}>
          <Droplets className="size-3.5" aria-hidden="true" />
          Car wash
        </Chip>
      </div>

      <p className="pt-4 pb-1.5 text-[11px] font-extrabold tracking-[0.1em] text-eyebrow uppercase">
        Search within
      </p>
      <RadiusSelect value={filters.radius} onChange={handlers.onRadius} />

      <div className="mt-5 flex items-center gap-2">
        {anyFilterActive && (
          <button
            type="button"
            onClick={onClear}
            className="inline-flex min-h-[50px] flex-1 items-center justify-center rounded-lg border-2 border-primary px-4 font-display text-base font-extrabold text-link transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            Clear filters
          </button>
        )}
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="inline-flex min-h-[50px] flex-1 items-center justify-center rounded-lg bg-primary px-4 font-display text-base font-extrabold text-primary-foreground transition-colors hover:bg-kaya-dark focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          Done
        </button>
      </div>
    </dialog>
  )
}
