// Directions deep links, shared by the desktop and phone cards.

/** Google Maps directions to the coordinates. */
export function gmapsHref(lat: number, lon: number): string {
  return `https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}`
}

// Waze universal deep link: opens the Waze app (or web) and starts navigation
// to the coordinates. navigate=yes routes immediately.
export function wazeHref(lat: number, lon: number): string {
  return `https://www.waze.com/ul?ll=${lat},${lon}&navigate=yes`
}
