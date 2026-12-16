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
  it('makes the live count the hero, with distance and price on one line', () => {
    const { container } = renderCard(hdbEntry({ lots_available: 62, distance_m: 289 }))
    const tile = container.querySelector('[data-led-tile]')
    expect(tile?.textContent).toContain('062')
    expect(tile?.textContent).toContain('LIVE')
    const meta = screen.getByText('289 m').closest('p')
    expect(meta?.textContent).toBe('289 m · $0.60/30min')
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
