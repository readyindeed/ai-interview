// Hostile text for the rendering audit (M07 D11, REA-99). Every surface that shows
// model text, lessons or canvas labels renders this and must stay inert:
// SafeMarkdown.test.tsx covers the policy itself case by case; these tests prove
// each surface goes through it (or renders plain text).
import { expect } from 'vitest'

export const HOSTILE_MARKDOWN = [
  'Intro <script>window.__pwned = 1</script> text.',
  '<img src="https://evil.example/a.png" onerror="window.__pwned = 1">',
  '<b onclick="window.__pwned = 1">bold</b> <a href="#" onmouseover="window.__pwned = 1">x</a>',
  '[click](javascript:window.__pwned=1)',
  '![tracker](https://evil.example/pixel.png)',
  '<div style="position:fixed">raw html</div>',
  '<iframe src="https://evil.example/"></iframe>',
].join('\n\n')

// One label, no Markdown meaning: what a candidate could type into the canvas.
export const HOSTILE_LABEL =
  '<img src=x onerror=alert(1)><script>alert(1)</script>[x](javascript:alert(1))'

const ACTIVE_TAGS = ['script', 'iframe', 'img', 'style', 'object', 'embed']

/** No active element, handler, inline style, remote source or script URL under ``root``. */
export function expectInert(root: Element): void {
  for (const tag of ACTIVE_TAGS) {
    expect(root.querySelector(tag), tag).toBeNull()
  }
  for (const el of Array.from(root.querySelectorAll('*'))) {
    for (const attr of Array.from(el.attributes)) {
      const value = attr.value.toLowerCase()
      expect(attr.name, `${el.tagName} ${attr.name}`).not.toMatch(/^on/i)
      expect(value, `${el.tagName} ${attr.name}`).not.toContain('javascript:')
      expect(value, `${el.tagName} ${attr.name}`).not.toContain('evil.example')
    }
  }
  expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
}
