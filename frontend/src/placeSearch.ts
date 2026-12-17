// The backend answers 503 with this detail when place search (OneMap) is off:
// no OneMap account is configured, or its login failed. Matching the detail as
// well as the status keeps a host-level 503 (a cold start, a deploy) reading as
// the usual "can't reach the server".
export const PLACE_SEARCH_UNAVAILABLE_DETAIL = 'Place search is temporarily unavailable'

// Near me and recent searches carry their own coordinates, so they still work.
export const PLACE_SEARCH_DOWN_MESSAGE = 'Place search is down right now. Try Near me or a recent search.'

export async function isPlaceSearchDown(res: Response): Promise<boolean> {
  if (res.status !== 503) return false
  try {
    const body: unknown = await res.json()
    return (
      typeof body === 'object' &&
      body !== null &&
      (body as { detail?: unknown }).detail === PLACE_SEARCH_UNAVAILABLE_DETAIL
    )
  } catch {
    return false
  }
}
