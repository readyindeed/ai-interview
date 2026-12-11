import type { ComponentProps } from 'react'
import Markdown, { type Components, type ExtraProps } from 'react-markdown'
import rehypeSanitize from 'rehype-sanitize'
import remarkGfm from 'remark-gfm'
import { safeUrlTransform, sanitizeSchema } from './safeMarkdownPolicy'

/*
 * The only place the app renders Markdown (M02 D13). Assistant messages come
 * from a model that read untrusted candidate text, so the output is treated as
 * untrusted too. Three independent layers keep it inert:
 *
 * 1. `skipHtml`: raw HTML in the Markdown (`<script>`, `<iframe>`, `<b
 *    onclick>`, …) is dropped before anything is rendered.
 * 2. rehype-sanitize with `sanitizeSchema`: GitHub's default schema, minus
 *    `img`, with link protocols cut down to http, https and mailto.
 * 3. `safeUrlTransform`: react-markdown's last check on every URL attribute.
 *    It runs after the sanitizer, so it also covers a schema mistake.
 *
 * Layers 2 and 3 live in `safeMarkdownPolicy.ts`, so tests can check each
 * one on its own.
 *
 * The M00 Content-Security-Policy (`img-src 'self' data:`) stays as a fourth,
 * browser-side layer. No component here loads anything remote.
 */

/**
 * A link that opens in a new tab without giving that tab a handle on this
 * page (`noopener`) or the page address (`noreferrer`). A link whose URL
 * `safeUrlTransform` or the sanitizer dropped has no `href`; it renders as
 * its text only.
 */
function SafeLink({ href, title, children }: ComponentProps<'a'> & ExtraProps) {
  if (!href) return <>{children}</>
  return (
    <a href={href} title={title} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  )
}

// Only links need a custom element; everything else uses react-markdown's
// plain HTML elements. No syntax highlighting (D13).
const components: Components = { a: SafeLink }

/**
 * A Markdown quote (`> ...`) rendered as its plain contents. Report text is
 * model output: a model "quoting" the candidate must not look like a quotation,
 * which the report shows only for stored messages (M06 D8, REA-73).
 */
function PlainQuote({ children }: ComponentProps<'blockquote'> & ExtraProps) {
  return <>{children}</>
}

const plainQuoteComponents: Components = { a: SafeLink, blockquote: PlainQuote }

interface Props {
  /** Markdown text. Never HTML: raw HTML in it is dropped. */
  children: string
  /** Render `> quotes` as plain text (report rationales and synthesis). */
  plainQuotes?: boolean
}

export default function SafeMarkdown({ children, plainQuotes = false }: Props) {
  return (
    <Markdown
      skipHtml
      remarkPlugins={[remarkGfm]}
      rehypePlugins={[[rehypeSanitize, sanitizeSchema]]}
      urlTransform={safeUrlTransform}
      components={plainQuotes ? plainQuoteComponents : components}
    >
      {children}
    </Markdown>
  )
}
