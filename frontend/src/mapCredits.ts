// Map credits. Stadia Maps' terms require crediting Stadia, OpenMapTiles and
// OpenStreetMap wherever their tiles are shown, so the credits never leave the
// map: on desktop they sit in Leaflet's usual bottom-right line, and on a phone
// they fold behind a small (i) button so a full-width strip of small print
// does not sit on top of the map the driver is reading.
export const MAP_CREDITS =
  '&copy; <a href="https://stadiamaps.com/" target="_blank" rel="noopener">Stadia Maps</a> ' +
  '&copy; <a href="https://openmaptiles.org/" target="_blank" rel="noopener">OpenMapTiles</a> ' +
  '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors'

// An "i" drawn as two strokes, without lucide's outer ring: the button already
// draws the circle.
const INFO_GLYPH =
  '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" ' +
  'stroke-width="3" stroke-linecap="round" aria-hidden="true" focusable="false">' +
  '<path d="M12 11v7"/><path d="M12 6.5h.01"/></svg>'

let nextId = 0

export interface CompactCredits {
  /** The control's root, ready to hand to Leaflet as a control container. */
  root: HTMLElement
  /** Fold the credits back behind the (i) button. */
  collapse: () => void
}

/**
 * The phone's credits: a 44px (i) button that opens the full credits line,
 * links and all, beside it. The text is always in the document, only hidden
 * while folded, so it stays one tap away.
 */
export function buildCompactCredits(doc: Document = document): CompactCredits {
  const id = `ehp-map-credits-${++nextId}`
  const root = doc.createElement('div')
  root.className = 'leaflet-control ehp-credits'

  const text = doc.createElement('div')
  text.id = id
  // Its own class, not Leaflet's attribution one: leaflet.css loads with the
  // lazy map chunk, after the app's styles, and its white background would
  // win over the theme's card colour at night.
  text.className = 'ehp-credits__text'
  text.innerHTML = MAP_CREDITS
  text.hidden = true

  const toggle = doc.createElement('button')
  toggle.type = 'button'
  toggle.className = 'ehp-credits__toggle'
  toggle.setAttribute('aria-label', 'Map credits')
  toggle.setAttribute('aria-controls', id)
  toggle.setAttribute('aria-expanded', 'false')
  toggle.innerHTML = `<span class="ehp-credits__icon">${INFO_GLYPH}</span>`

  const setOpen = (open: boolean) => {
    text.hidden = !open
    toggle.setAttribute('aria-expanded', String(open))
  }
  toggle.addEventListener('click', () => setOpen(toggle.getAttribute('aria-expanded') !== 'true'))

  root.append(text, toggle)
  return { root, collapse: () => setOpen(false) }
}
