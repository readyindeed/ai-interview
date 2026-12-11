import { render } from '@testing-library/react'
import Markdown from 'react-markdown'
import rehypeSanitize from 'rehype-sanitize'
import { describe, expect, it } from 'vitest'
import SafeMarkdown from './SafeMarkdown'
import { safeUrlTransform, sanitizeSchema } from './safeMarkdownPolicy'

function renderMarkdown(text: string): HTMLElement {
  return render(<SafeMarkdown>{text}</SafeMarkdown>).container
}

/** Every attribute value in the rendered output, for "no trace of X" checks. */
function allAttributes(root: HTMLElement): string[] {
  return Array.from(root.querySelectorAll('*')).flatMap((el) =>
    Array.from(el.attributes).map((attr) => `${attr.name}=${attr.value}`),
  )
}

// Everything the renderer must neutralize (acceptance criteria, D13).
const HOSTILE: Record<string, string> = {
  script: 'Hello <script>alert(1)</script> world',
  scriptBlock: '<script>\nalert(1)\n</script>',
  inlineHandler:
    '<b onclick="alert(1)">bold</b> and <a href="#" onmouseover="alert(1)">x</a>',
  iframe: '<iframe src="https://evil.example/"></iframe>',
  rawHtmlBlock: '<div style="position:fixed">\n\n**inside**\n\n</div>',
  htmlImage: '<img src="https://evil.example/a.png" onerror="alert(1)">',
  javascriptLink: '[click](javascript:alert(1))',
  javascriptLinkMixedCase: '[click](JaVaScRiPt:alert(1))',
  javascriptLinkEncoded: '[click](java%0Ascript:alert(1))',
  javascriptLinkWhitespace: '[click](<java\tscript:alert(1)>)',
  dataLink:
    '[click](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)',
  vbscriptLink: '[click](vbscript:msgbox(1))',
  remoteImage: '![tracker](https://evil.example/pixel.png)',
  dataImage: '![x](data:image/png;base64,iVBORw0KGgo=)',
  referenceImage: '![tracker][ref]\n\n[ref]: https://evil.example/pixel.png',
  imageInsideLink:
    '[![tracker](https://evil.example/p.png)](https://example.com)',
  autolinkedImage:
    'See https://evil.example/pixel.png and <https://evil.example/b.gif>',
}

describe('SafeMarkdown neutralizes hostile input', () => {
  it.each(Object.entries(HOSTILE))('%s', (_name, text) => {
    const root = renderMarkdown(text)

    for (const tag of ['script', 'iframe', 'img', 'style', 'object', 'embed']) {
      expect(root.querySelector(tag)).toBeNull()
    }
    // No raw HTML survives: no event handlers, inline styles or foreign URLs.
    for (const attr of allAttributes(root)) {
      expect(attr).not.toMatch(/^on/i)
      expect(attr).not.toMatch(/^style=/i)
      expect(attr).not.toMatch(/^src=/i)
      expect(attr.toLowerCase()).not.toContain('javascript:')
      expect(attr.toLowerCase()).not.toContain('vbscript:')
      expect(attr.toLowerCase()).not.toContain('data:')
    }
    // Every link left is an absolute http(s) or mailto URL.
    for (const link of root.querySelectorAll('a[href]')) {
      expect(link.getAttribute('href')).toMatch(/^(https?|mailto):/)
    }
  })

  it('drops inline HTML tags instead of showing them as text', () => {
    // Inline tags are dropped one by one; the text between them is ordinary,
    // inert text (CommonMark keeps it outside the tags).
    const root = renderMarkdown('Hello <script>alert(1)</script> world')
    expect(root.textContent).not.toContain('<script>')
    expect(root.textContent).not.toContain('</script>')
    expect(root.textContent).toBe('Hello alert(1) world')
  })

  it('drops an HTML block with its content', () => {
    const root = renderMarkdown(HOSTILE.scriptBlock)
    expect(root.textContent).toBe('')
  })

  it('keeps Markdown inside a raw HTML block, without the block', () => {
    const root = renderMarkdown(HOSTILE.rawHtmlBlock)
    expect(root.querySelector('div')).toBeNull()
    expect(root.querySelector('strong')?.textContent).toBe('inside')
  })

  it('keeps the text of a blocked link but not the link', () => {
    const root = renderMarkdown(HOSTILE.javascriptLink)
    expect(root.textContent).toContain('click')
    expect(root.querySelector('a')).toBeNull()
  })

  it('turns an autolinked image URL into a link, never an image', () => {
    const root = renderMarkdown(HOSTILE.autolinkedImage)
    const hrefs = Array.from(root.querySelectorAll('a')).map((a) =>
      a.getAttribute('href'),
    )
    expect(hrefs).toEqual([
      'https://evil.example/pixel.png',
      'https://evil.example/b.gif',
    ])
  })

  it('never renders an <img>, whatever the input', () => {
    const inputs = [
      ...Object.values(HOSTILE),
      '![a](/local.png)',
      '![a](https://example.com/a.png "title")',
      '<picture><source srcset="https://evil.example/a.png"><img src="x"></picture>',
      '| a |\n|---|\n| ![x](https://evil.example/t.png) |',
      '- ![x](https://evil.example/l.png)',
      '> ![x](https://evil.example/q.png)',
    ]
    for (const text of inputs) {
      expect(renderMarkdown(text).querySelector('img')).toBeNull()
    }
  })
})

describe('SafeMarkdown renders allowed Markdown', () => {
  it('renders headings, emphasis and paragraphs', () => {
    const root = renderMarkdown('# Title\n\n## Part\n\nSome **bold** and *em*.')
    expect(root.querySelector('h1')?.textContent).toBe('Title')
    expect(root.querySelector('h2')?.textContent).toBe('Part')
    expect(root.querySelector('strong')?.textContent).toBe('bold')
    expect(root.querySelector('em')?.textContent).toBe('em')
  })

  it('renders ordered, unordered and task lists', () => {
    const root = renderMarkdown(
      '- one\n- two\n\n1. first\n2. second\n\n- [x] done',
    )
    expect(root.querySelectorAll('ul > li')).toHaveLength(3)
    expect(root.querySelectorAll('ol > li')).toHaveLength(2)
    const box = root.querySelector('input[type="checkbox"]')
    expect(box).not.toBeNull()
    expect(box).toHaveProperty('checked', true)
    expect(box).toHaveProperty('disabled', true)
  })

  it('renders GFM tables', () => {
    const root = renderMarkdown(
      '| Store | Reads/s |\n|---|---:|\n| Redis | 100k |\n| Postgres | 10k |',
    )
    const table = root.querySelector('table')
    expect(table).not.toBeNull()
    expect(
      Array.from(root.querySelectorAll('th')).map((th) => th.textContent),
    ).toEqual(['Store', 'Reads/s'])
    expect(root.querySelectorAll('tbody tr')).toHaveLength(2)
  })

  it('renders inline code and fenced code blocks as text', () => {
    const root = renderMarkdown(
      'Use `GET /urls`.\n\n```python\nprint("<b>hi</b>")\n```',
    )
    expect(root.querySelector('p code')?.textContent).toBe('GET /urls')
    const block = root.querySelector('pre > code')
    expect(block?.textContent).toBe('print("<b>hi</b>")\n')
    // The HTML inside the code block is text, not markup.
    expect(block?.querySelector('b')).toBeNull()
  })

  it('renders http, https and mailto links that open safely', () => {
    const root = renderMarkdown(
      '[a](http://example.com/a) [b](https://example.com/b?q=1#x) [c](mailto:me@example.com)',
    )
    const links = Array.from(root.querySelectorAll('a'))
    expect(links.map((a) => a.getAttribute('href'))).toEqual([
      'http://example.com/a',
      'https://example.com/b?q=1#x',
      'mailto:me@example.com',
    ])
    for (const link of links) {
      expect(link.getAttribute('target')).toBe('_blank')
      expect(link.getAttribute('rel')).toBe('noopener noreferrer')
    }
  })

  it('autolinks bare URLs', () => {
    const link = renderMarkdown(
      'Read https://example.com/docs now.',
    ).querySelector('a')
    expect(link?.getAttribute('href')).toBe('https://example.com/docs')
    expect(link?.getAttribute('rel')).toBe('noopener noreferrer')
  })

  it('keeps relative and fragment links as text only', () => {
    const root = renderMarkdown('[api](/api/sessions) [top](#top) [rel](foo)')
    expect(root.querySelector('a')).toBeNull()
    expect(root.textContent).toContain('api')
    expect(root.textContent).toContain('top')
  })
})

// The two link layers are tested on their own as well: if one is ever
// misconfigured, the other must still hold (pitfall in the task notes).
describe('link layers', () => {
  describe('safeUrlTransform (react-markdown layer)', () => {
    it.each([
      'http://example.com/',
      'https://example.com/a?b=1#c',
      'HTTPS://EXAMPLE.COM/',
      'mailto:me@example.com',
    ])('allows %s', (url) => {
      expect(safeUrlTransform(url)).not.toBeNull()
    })

    it.each([
      'javascript:alert(1)',
      'JAVASCRIPT:alert(1)',
      ' javascript:alert(1)',
      'java\tscript:alert(1)',
      'java\nscript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'vbscript:msgbox(1)',
      'file:///etc/passwd',
      'ftp://example.com/',
      'xmpp:me@example.com',
      '/api/sessions',
      '#top',
      'foo',
      '//evil.example/',
      '',
    ])('rejects %j', (url) => {
      expect(safeUrlTransform(url)).toBeNull()
    })
  })

  describe('sanitizeSchema (rehype-sanitize layer)', () => {
    /** Render with the schema only: react-markdown's own URL check is switched off. */
    function schemaOnly(text: string): HTMLElement {
      return render(
        <Markdown
          rehypePlugins={[[rehypeSanitize, sanitizeSchema]]}
          urlTransform={(url) => url}
        >
          {text}
        </Markdown>,
      ).container
    }

    it('allows only http, https and mailto hrefs', () => {
      expect(sanitizeSchema.protocols.href).toEqual(['http', 'https', 'mailto'])
    })

    it('has no img element', () => {
      expect(sanitizeSchema.tagNames).not.toContain('img')
      expect(sanitizeSchema.attributes.img).toBeUndefined()
    })

    it.each([
      '[x](javascript:alert(1))',
      '[x](data:text/html,hi)',
      '[x](vbscript:msgbox(1))',
      '[x](xmpp:me@example.com)',
    ])('removes the href of %s', (text) => {
      const link = schemaOnly(text).querySelector('a')
      expect(link?.getAttribute('href') ?? null).toBeNull()
    })

    it('removes Markdown images', () => {
      const root = schemaOnly(
        '![x](https://evil.example/p.png) ![y](data:image/png;base64,AA==)',
      )
      expect(root.querySelector('img')).toBeNull()
    })
  })
})

describe('SafeMarkdown plainQuotes (REA-73)', () => {
  it('renders a Markdown quote as plain text, keeping its words', () => {
    const { container } = render(
      <SafeMarkdown plainQuotes>
        {'> "I said this"\n\nThen more.'}
      </SafeMarkdown>,
    )
    expect(container.querySelector('blockquote')).toBeNull()
    expect(container.textContent).toContain('"I said this"')
    expect(container.textContent).toContain('Then more.')
  })

  it('keeps quotes by default (assistant messages)', () => {
    const { container } = render(<SafeMarkdown>{'> quoted'}</SafeMarkdown>)
    expect(container.querySelector('blockquote')).not.toBeNull()
  })

  it('stays inert with plainQuotes', () => {
    const { container } = render(
      <SafeMarkdown plainQuotes>
        {
          '> <script>alert(1)</script> [x](javascript:alert(1)) ![t](https://evil.example/p.png)'
        }
      </SafeMarkdown>,
    )
    expect(container.querySelectorAll('script, img')).toHaveLength(0)
    expect(container.innerHTML).not.toContain('javascript:')
    expect(container.innerHTML).not.toContain('evil.example')
  })
})
