import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type Ref } from 'react'
import { cn } from '@/lib/utils'
import type { SheetHeights, SheetSnap } from '@/sheet'

// The phone's results sheet, in the pattern drivers know from Google Maps and
// Grab. Three resting points:
//
//   peek  the full map, with only the sheet's header showing
//   half  the map and about three results
//   full  the whole list, up to the search pill
//
// It is dragged by its grip (the handle and header row) and nothing else, so
// the list inside scrolls normally. While dragging only `transform` changes;
// the resting height is committed on release. The handle is also a button: a
// tap steps between the resting points and the arrow keys move it, so the
// sheet works without dragging at all.

const ORDER: SheetSnap[] = ['peek', 'half', 'full']
const DRAG_THRESHOLD_PX = 4
const FLICK_PX_PER_MS = 0.5

const SNAP_WORDS: Record<SheetSnap, string> = {
  peek: 'Showing the full map',
  half: 'Showing the map and results',
  full: 'Showing the full list',
}

interface Props {
  snap: SheetSnap
  onSnapChange: (snap: SheetSnap) => void
  heights: SheetHeights
  /** The header row inside the grip: eyebrow, Saved, Sort. */
  header: ReactNode
  children: ReactNode
  scrollRef?: Ref<HTMLDivElement>
  label: string
}

export function ResultsSheet({ snap, onSnapChange, heights, header, children, scrollRef, label }: Props) {
  const sheetRef = useRef<HTMLElement>(null)
  const dragRef = useRef<{
    pointerId: number
    startY: number
    startVisible: number
    lastY: number
    lastT: number
    velocity: number
    moved: boolean
  } | null>(null)
  // A drag that ended on the handle must not also count as a tap on it.
  const suppressClick = useRef(false)
  const [dragging, setDragging] = useState(false)
  const [announcement, setAnnouncement] = useState('')
  const visible = heights[snap]
  const hidden = heights.full - visible

  // Position the sheet. Written to the DOM directly, not through React's style
  // prop, so a drag can move it without re-rendering the list, and a release
  // that lands back on the same resting point still puts it back.
  const place = useCallback(
    (visiblePx: number) => {
      const el = sheetRef.current
      if (el) el.style.transform = `translateY(${heights.full - visiblePx}px)`
    },
    [heights.full],
  )
  useLayoutEffect(() => {
    place(visible)
  }, [place, visible])

  // Announce the resting point after it changes, then clear the message.
  const firstSnap = useRef(true)
  useEffect(() => {
    if (firstSnap.current) {
      firstSnap.current = false
      return
    }
    setAnnouncement(SNAP_WORDS[snap])
    const t = setTimeout(() => setAnnouncement(''), 1000)
    return () => clearTimeout(t)
  }, [snap])

  const step = useCallback(
    (dir: 1 | -1) => {
      const i = ORDER.indexOf(snap)
      const next = ORDER[Math.max(0, Math.min(ORDER.length - 1, i + dir))]
      if (next !== snap) onSnapChange(next)
    },
    [onSnapChange, snap],
  )

  function nearestSnap(visiblePx: number, velocity: number): SheetSnap {
    // A flick goes one resting point in its direction; anything slower settles
    // on the nearest one.
    if (Math.abs(velocity) > FLICK_PX_PER_MS) {
      const i = ORDER.indexOf(snap)
      const dir = velocity < 0 ? 1 : -1 // finger moving up shows more sheet
      return ORDER[Math.max(0, Math.min(ORDER.length - 1, i + dir))]
    }
    let best: SheetSnap = 'peek'
    for (const s of ORDER) {
      if (Math.abs(heights[s] - visiblePx) < Math.abs(heights[best] - visiblePx)) best = s
    }
    return best
  }

  function clampVisible(px: number) {
    return Math.max(heights.peek, Math.min(heights.full, px))
  }

  function onPointerDown(e: React.PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return
    // Controls in the header (Saved, Sort) keep their own taps. The handle is
    // a button too, but it is the grip's own: a drag may start on it.
    const control = (e.target as HTMLElement).closest('button, select, a, input, label')
    if (control && !(control as HTMLElement).dataset.sheetHandle) return
    dragRef.current = {
      pointerId: e.pointerId,
      startY: e.clientY,
      startVisible: visible,
      lastY: e.clientY,
      lastT: e.timeStamp,
      velocity: 0,
      moved: false,
    }
    suppressClick.current = false
  }

  function onPointerMove(e: React.PointerEvent<HTMLDivElement>) {
    const d = dragRef.current
    if (!d || d.pointerId !== e.pointerId) return
    const dy = e.clientY - d.startY
    if (!d.moved) {
      if (Math.abs(dy) < DRAG_THRESHOLD_PX) return
      d.moved = true
      setDragging(true)
      // Capture only once this is a drag. Capturing on press would retarget a
      // plain tap's click away from the handle button.
      e.currentTarget.setPointerCapture?.(e.pointerId)
    }
    const dt = Math.max(1, e.timeStamp - d.lastT)
    d.velocity = (e.clientY - d.lastY) / dt
    d.lastY = e.clientY
    d.lastT = e.timeStamp
    place(clampVisible(d.startVisible - dy))
  }

  function endDrag(e: React.PointerEvent<HTMLDivElement>) {
    const d = dragRef.current
    if (!d || d.pointerId !== e.pointerId) return
    dragRef.current = null
    if (!d.moved) return
    setDragging(false)
    const target = nearestSnap(clampVisible(d.startVisible - (e.clientY - d.startY)), d.velocity)
    if (target === snap) place(visible)
    else onSnapChange(target)
  }

  function onHandleClick() {
    if (suppressClick.current) {
      suppressClick.current = false
      return
    }
    // Tapping steps up, and from the top it drops back to the middle.
    onSnapChange(snap === 'full' ? 'half' : snap === 'half' ? 'full' : 'half')
  }

  return (
    <section
      ref={sheetRef}
      aria-label={label}
      data-sheet-snap={snap}
      className={cn(
        'results-sheet absolute inset-x-0 bottom-0 z-20 flex flex-col rounded-t-[22px] bg-background shadow-[0_-4px_16px_rgba(0,0,0,0.15)]',
        dragging && 'is-dragging',
      )}
      style={{ height: heights.full }}
    >
      <div
        className="sheet-grip shrink-0 px-4"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={(e) => {
          if (dragRef.current?.moved) suppressClick.current = true
          endDrag(e)
        }}
        onPointerCancel={endDrag}
        onLostPointerCapture={(e) => {
          if (dragRef.current) endDrag(e)
        }}
      >
        <button
          type="button"
          data-sheet-handle="true"
          onClick={onHandleClick}
          onKeyDown={(e) => {
            if (e.key === 'ArrowUp') {
              e.preventDefault()
              step(1)
            } else if (e.key === 'ArrowDown') {
              e.preventDefault()
              step(-1)
            }
          }}
          aria-label={`Results sheet. ${SNAP_WORDS[snap]}. Tap to ${
            snap === 'full' ? 'show the map' : 'show more results'
          }, or use the up and down arrow keys.`}
          className="mx-auto -mb-2 flex h-11 w-full max-w-28 items-center justify-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="h-[5px] w-11 rounded-full bg-[#cdbf9f] dark:bg-hairline" aria-hidden="true" />
        </button>
        {header}
      </div>
      <div
        ref={scrollRef}
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
        // The part of the sheet below the screen edge would otherwise hide the
        // end of the list; pad the list by it so every card can scroll into view.
        style={{ paddingBottom: hidden }}
      >
        {children}
      </div>
      <p className="sr-only" aria-live="polite">
        {announcement}
      </p>
    </section>
  )
}
