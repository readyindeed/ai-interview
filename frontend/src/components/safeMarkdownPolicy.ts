import { defaultSchema } from 'rehype-sanitize'

// The URL and element policy of SafeMarkdown (M02 D13). See SafeMarkdown.tsx
// for how the layers fit together.

const ALLOWED_PROTOCOLS = ['http', 'https', 'mailto']

/** GitHub's sanitize schema without images, and with fewer link protocols. */
export const sanitizeSchema = {
  ...defaultSchema,
  tagNames: (defaultSchema.tagNames ?? []).filter((tag) => tag !== 'img'),
  attributes: Object.fromEntries(
    Object.entries(defaultSchema.attributes ?? {}).filter(
      ([tag]) => tag !== 'img',
    ),
  ),
  protocols: {
    ...defaultSchema.protocols,
    href: ALLOWED_PROTOCOLS,
  },
}

/**
 * Keep a URL only when it is absolute and uses http, https or mailto.
 *
 * `new URL` applies the browser's own parsing rules (lower-cased scheme,
 * stripped tabs and newlines), so the check sees what a browser would follow.
 * Relative and fragment URLs fail to parse without a base and are dropped:
 * the assistant has no reason to link into the app itself.
 */
export function safeUrlTransform(url: string): string | null {
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return null
  }
  const scheme = parsed.protocol.slice(0, -1) // "https:" -> "https"
  return ALLOWED_PROTOCOLS.includes(scheme) ? parsed.href : null
}
