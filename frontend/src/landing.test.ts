import { describe, expect, it } from 'vitest'
import html from '../index.html?raw'
import robots from '../public/robots.txt?raw'
import sitemap from '../public/sitemap.xml?raw'

// Search engines index what index.html serves before any JavaScript runs.
// These checks pin the crawlable surface: the meta description, the JSON-LD
// and the sitemap. The page shows nothing outside #root, so there is no
// visible About copy below the app.
describe('crawlable landing content', () => {
  const doc = new DOMParser().parseFromString(html, 'text/html')

  it('renders nothing visible outside #root', () => {
    const children = Array.from(doc.body.children)
    const root = children.find((el) => el.id === 'root')
    expect(root).toBeDefined()
    expect(root!.children).toHaveLength(0)
    expect(root!.textContent?.trim()).toBe('')
    expect(children.filter((el) => el !== root).map((el) => el.tagName)).toEqual(['SCRIPT'])
    expect(doc.getElementById('ehparkleh-about')).toBeNull()
  })

  it('keeps the meta description', () => {
    expect(doc.querySelector('meta[name="description"]')?.getAttribute('content')).toBe(
      'Find parking near you in Singapore, right now.',
    )
  })

  it('embeds valid schema.org JSON-LD for the app', () => {
    const match = html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)
    expect(match).not.toBeNull()
    const ld = JSON.parse(match![1]) as Record<string, unknown>
    expect(ld['@context']).toBe('https://schema.org')
    expect(ld['@type']).toBe('WebApplication')
    expect(ld.name).toBe('EhParkLeh')
    expect(ld.url).toBe('https://ehparkleh.vercel.app/')
    expect(ld.isAccessibleForFree).toBe(true)
  })

  it('keeps canonical URL, robots, and sitemap aligned', () => {
    expect(html).toContain('<link rel="canonical" href="https://ehparkleh.vercel.app/" />')
    expect(robots).toMatch(/^Allow: \/$/m)
    expect(robots).toContain('Sitemap: https://ehparkleh.vercel.app/sitemap.xml')
    expect(sitemap).toContain('<loc>https://ehparkleh.vercel.app/</loc>')
  })
})
