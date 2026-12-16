// The search filters, as both the desktop filter bar and the phone's chip row
// and Filters panel present them.

/** The radius a search starts with. */
export const DEFAULT_RADIUS = 500

// Category filter chips, mapped to the backend `category` query param.
// null = "All" (no category filter).
export const CATEGORY_CHIPS: { label: string; value: string | null }[] = [
  { label: 'All', value: null },
  { label: 'HDB', value: 'HDB' },
  { label: 'Malls', value: 'Mall' },
  { label: 'Street', value: 'Street' },
  { label: 'Private', value: 'Private' },
]

export interface FilterState {
  category: string | null
  freeSunPh: boolean
  hasLots: boolean
  hasEv: boolean
  hasCarwash: boolean
  radius: number
}

export interface FilterHandlers {
  onCategory: (c: string | null) => void
  onFreeSunPh: (v: boolean) => void
  onHasLots: (v: boolean) => void
  onHasEv: (v: boolean) => void
  onHasCarwash: (v: boolean) => void
  onRadius: (r: number) => void
}

/**
 * How many settings are in force that the phone's chip row (All, HDB, Has lots,
 * EV, Malls) does not show, for the count on its Filters button.
 */
export function hiddenFilterCount(f: FilterState): number {
  return (
    (f.category === 'Street' || f.category === 'Private' ? 1 : 0) +
    (f.freeSunPh ? 1 : 0) +
    (f.hasCarwash ? 1 : 0) +
    (f.radius !== DEFAULT_RADIUS ? 1 : 0)
  )
}
