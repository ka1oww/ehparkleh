import { describe, expect, it } from 'vitest'
import { isPlaceSearchDown, PLACE_SEARCH_UNAVAILABLE_DETAIL } from './placeSearch'

function reply(status: number, json: () => Promise<unknown>) {
  return { status, json } as unknown as Response
}

describe('isPlaceSearchDown', () => {
  it('recognises the backend place-search 503', async () => {
    expect(await isPlaceSearchDown(reply(503, async () => ({ detail: PLACE_SEARCH_UNAVAILABLE_DETAIL })))).toBe(true)
  })

  it('leaves other failures to the usual messages', async () => {
    expect(await isPlaceSearchDown(reply(502, async () => ({ detail: PLACE_SEARCH_UNAVAILABLE_DETAIL })))).toBe(false)
    expect(await isPlaceSearchDown(reply(503, async () => ({ detail: 'Service Unavailable' })))).toBe(false)
    expect(await isPlaceSearchDown(reply(503, async () => { throw new SyntaxError('html page') }))).toBe(false)
  })
})
