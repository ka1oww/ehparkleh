import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MobileCarparkCard } from './MobileCarparkCard'
import { ForecastLine } from './ForecastLine'
import type { ParkingEntry } from '@/types'

function hdbEntry(overrides: Partial<Extract<ParkingEntry, { source: 'hdb' }>> = {}): ParkingEntry {
  return {
    source: 'hdb',
    id: 'cp1',
    name: null,
    address: 'BLK 123 TEST STREET',
    lat: 1.37,
    lon: 103.85,
    distance_m: 250,
    lots_available: 40,
    total_lots: 100,
    type: 'Multi-storey',
    category: 'HDB',
    rate: {
      known: true,
      summary: '$0.60/30min',
      first_hour: null,
      subsequent_half_hour: 0.6,
      weekday_raw: null,
      saturday_raw: null,
      sunday_ph_raw: null,
    },
    free_parking_info: null,
    sources: ['hdb'],
    ev: false,
    ev_total: null,
    ev_available: null,
    ev_operators: [],
    ev_max_power_kw: null,
    carwash: false,
    carwash_operator: null,
    ...overrides,
  }
}

const noop = () => {}
const AHEAD = '2099-01-01T09:40:00.000Z'

function renderCard(entry: ParkingEntry, selected = false) {
  return render(
    <MobileCarparkCard
      entry={entry}
      selected={selected}
      onSelect={noop}
      isFavourite={false}
      onToggleFavourite={noop}
    />,
  )
}

describe('MobileCarparkCard', () => {
  it('makes the live count the hero, with distance and one short price on one line', () => {
    const { container } = renderCard(hdbEntry({ lots_available: 62, distance_m: 289 }))
    const tile = container.querySelector('[data-led-tile]')
    expect(tile?.textContent).toContain('062')
    expect(tile?.textContent).toContain('LIVE')
    // "$0.60/30min" becomes one hourly price; the dot between is drawn, and a
    // screen reader hears a comma there instead.
    const meta = container.querySelector('[data-card-meta]')
    expect(meta?.textContent).toBe('289 m, $1.20/hr')
    // Nothing on the closed card's second line is cut off.
    expect(meta?.className).not.toMatch(/truncate/)
    expect(meta?.className).toContain('text-[14px]')
  })

  it('says once that a carpark is for season parking only, closed and opened', () => {
    const base = hdbEntry() as Extract<ParkingEntry, { source: 'hdb' }>
    const entry = hdbEntry({
      rate: { ...base.rate, known: false, season_only: true, summary: 'Season parking only', subsequent_half_hour: null },
    })
    const closed = renderCard(entry)
    expect(screen.getAllByText('Season parking only')).toHaveLength(1)
    closed.unmount()
    renderCard(entry, true)
    expect(screen.getAllByText('Season parking only')).toHaveLength(1)
    expect(screen.queryByText('Rate unknown')).toBeNull()
  })

  it('keeps the full rate for the opened card', () => {
    const base = hdbEntry() as Extract<ParkingEntry, { source: 'hdb' }>
    const { container } = renderCard(
      hdbEntry({ distance_m: 289, rate: { ...base.rate, summary: '$0.60 / 30 min (max $12/day)' } }),
      true,
    )
    expect(container.querySelector('[data-card-meta]')?.textContent).toBe(
      '289 m · $0.60 / 30 min (max $12/day)',
    )
  })

  it('lights LIVE with a green dot, and only LIVE', () => {
    const live = renderCard(hdbEntry())
    expect(live.container.querySelector('[data-led-tag="live"] [data-led-dot]')).not.toBeNull()
    live.unmount()

    const recent = render(
      <MobileCarparkCard
        entry={hdbEntry()}
        selected={false}
        onSelect={noop}
        isFavourite={false}
        onToggleFavourite={noop}
        availabilityFreshness="recent"
      />,
    )
    expect(recent.container.querySelector('[data-led-tag]')?.textContent).toBe('RECENT')
    expect(recent.container.querySelector('[data-led-dot]')).toBeNull()
    recent.unmount()

    const saved = render(
      <MobileCarparkCard entry={hdbEntry()} selected={false} onSelect={noop} isFavourite={false} onToggleFavourite={noop} stale />,
    )
    expect(saved.container.querySelector('[data-led-tag]')?.textContent).toBe('SAVED')
    expect(saved.container.querySelector('[data-led-dot]')).toBeNull()
    saved.unmount()

    const none = renderCard(hdbEntry({ lots_available: null, total_lots: null }))
    expect(none.container.querySelector('[data-led-tag]')?.textContent).toBe('NO DATA')
    expect(none.container.querySelector('[data-led-dot]')).toBeNull()
  })

  it('drops "of N" from the opened tile, and the extra no-count line from the closed card', () => {
    const opened = renderCard(hdbEntry({ lots_available: 379, total_lots: 563 }), true)
    expect(opened.container.querySelector('[data-led-tag]')?.textContent).toBe('LIVE')
    expect(opened.container.querySelector('[data-led-tile]')?.textContent).not.toMatch(/OF/)
    opened.unmount()

    renderCard(hdbEntry({ lots_available: null, total_lots: null }))
    expect(screen.queryByText('No live count')).not.toBeInTheDocument()
  })

  it('keeps Share and Waze inside the opened card', () => {
    const { rerender } = renderCard(hdbEntry())
    expect(screen.queryByRole('link', { name: /waze/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /share/i })).not.toBeInTheDocument()

    rerender(
      <MobileCarparkCard entry={hdbEntry()} selected onSelect={noop} isFavourite={false} onToggleFavourite={noop} />,
    )
    expect(screen.getByRole('link', { name: /waze/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /share/i })).toBeInTheDocument()
  })

  it('opens when tapped', () => {
    const onSelect = vi.fn()
    render(
      <MobileCarparkCard entry={hdbEntry()} selected={false} onSelect={onSelect} isFavourite={false} onToggleFavourite={noop} />,
    )
    fireEvent.click(screen.getByRole('button', { name: /open blk 123 test street/i }))
    expect(onSelect).toHaveBeenCalledWith('cp1')
  })

  it('shows no forecast line when the API sends no forecast field', () => {
    const { container } = renderCard(hdbEntry())
    expect(container.querySelector('[data-forecast-line]')).toBeNull()
    expect(screen.queryByText('FORECAST')).not.toBeInTheDocument()
  })

  it('shows no forecast line for a null or malformed forecast, opened or not', () => {
    for (const forecast of [null, { lots_available: -3, at: AHEAD }, { lots_available: 5, at: 'soon' }]) {
      const { container, unmount } = renderCard(hdbEntry({ forecast }), true)
      expect(container.querySelector('[data-forecast-line]')).toBeNull()
      unmount()
    }
  })

  it('shows a forecast the API supplies on its own line, tagged FORECAST', () => {
    const { container } = renderCard(hdbEntry({ lots_available: 200, forecast: { lots_available: 192, at: AHEAD } }))
    const line = container.querySelector('[data-forecast-line]')
    expect(line).not.toBeNull()
    expect(line?.textContent).toContain('About 192 at 5.40pm')
    expect(line?.textContent).toContain('FORECAST')
    // The hero is still the live count, not the forecast.
    expect(container.querySelector('[data-led-tile]')?.textContent).toContain('200')
  })
})

describe('ForecastLine', () => {
  it('renders nothing for a forecast already past', () => {
    const { container } = render(
      <ForecastLine forecast={{ lots_available: 10, at: '2026-12-16T08:00:00.000Z' }} now={Date.parse('2026-12-16T09:00:00.000Z')} />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})
