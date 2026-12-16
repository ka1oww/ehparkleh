import { describe, expect, it } from 'vitest'
import { buildCompactCredits } from './mapCredits'

describe('buildCompactCredits', () => {
  it('holds the full credits, with their links, behind a folded (i) button', () => {
    const { root } = buildCompactCredits()
    const text = root.querySelector<HTMLElement>('.ehp-credits__text')!
    const toggle = root.querySelector('button')!

    expect(text.textContent).toContain('Stadia Maps')
    expect(text.textContent).toContain('OpenMapTiles')
    expect(text.textContent).toContain('OpenStreetMap contributors')
    const links = [...text.querySelectorAll('a')].map((a) => a.getAttribute('href'))
    expect(links).toEqual([
      'https://stadiamaps.com/',
      'https://openmaptiles.org/',
      'https://www.openstreetmap.org/copyright',
    ])
    expect(text.hidden).toBe(true)
    expect(toggle).toHaveAttribute('aria-label', 'Map credits')
    expect(toggle).toHaveAttribute('aria-controls', text.id)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
  })

  it('opens on a tap, closes on another, and folds when asked', () => {
    const { root, collapse } = buildCompactCredits()
    const text = root.querySelector<HTMLElement>('.ehp-credits__text')!
    const toggle = root.querySelector('button')!

    toggle.click()
    expect(text.hidden).toBe(false)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    toggle.click()
    expect(text.hidden).toBe(true)

    toggle.click()
    collapse()
    expect(text.hidden).toBe(true)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
  })

  it('gives each map its own credits id', () => {
    expect(buildCompactCredits().root.querySelector('.ehp-credits__text')!.id).not.toBe(
      buildCompactCredits().root.querySelector('.ehp-credits__text')!.id,
    )
  })
})
