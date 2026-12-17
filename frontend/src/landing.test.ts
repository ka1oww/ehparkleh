import { describe, expect, it } from 'vitest'
import html from '../index.html?raw'
import robots from '../public/robots.txt?raw'
import sitemap from '../public/sitemap.xml?raw'

// Search engines index what index.html serves before any JavaScript runs.
// These checks pin the crawlable surface: the meta description, the JSON-LD
// and the sitemap. The page shows nothing outside #root, so there is no
// visible About copy below the app.
describe('crawlable landing content', () => {
  it('renders nothing visible outside #root', () => {
    const body = html.slice(html.indexOf('<body>'), html.indexOf('</body>'))
    expect(body).toContain('<div id="root"></div>')
    expect(body).not.toMatch(/<(section|h1|h2|p)\b/)
    expect(html).not.toContain('ehparkleh-about')
  })

  it('keeps the meta description', () => {
    expect(html).toContain(
      '<meta name="description" content="Find parking near you in Singapore, right now." />',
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
