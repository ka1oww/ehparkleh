// Resting points of the phone's results sheet (components/ResultsSheet.tsx):
//
//   peek  the full map, with only the sheet's header showing
//   half  the map and about three results
//   full  the whole list, up to the search pill

export type SheetSnap = 'peek' | 'half' | 'full'

const PEEK_PX = 104

export interface SheetHeights {
  peek: number
  half: number
  full: number
}

/**
 * Visible sheet height at each resting point, for a container `height` px tall
 * whose top `topInset` px (the search pill) the sheet must never cover.
 */
export function sheetHeights(height: number, topInset: number): SheetHeights {
  const full = Math.max(PEEK_PX, height - topInset)
  const half = Math.min(full, Math.max(PEEK_PX + 120, Math.round(height * 0.46)))
  return { peek: PEEK_PX, half, full }
}
