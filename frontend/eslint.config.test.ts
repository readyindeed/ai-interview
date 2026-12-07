// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { ESLint } from 'eslint'
import { describe, expect, it } from 'vitest'

// M00 D4 (no state library) and M04 D1: app code never imports zustand.
// React Flow uses it internally, which is accepted; only direct imports are
// forbidden. The ESLint rule enforces it; these tests prove the rule is on.

const FRONTEND = fileURLToPath(new URL('.', import.meta.url))
const SRC = join(FRONTEND, 'src')

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(path)
    return /\.(ts|tsx)$/.test(entry.name) ? [path] : []
  })
}

// Any `from 'zustand'`, `from "zustand/..."`, `import('zustand')` or
// `require('zustand')`.
const ZUSTAND_IMPORT =
  /(?:from\s*|import\s*\(\s*|require\s*\(\s*)['"]zustand(?:\/[^'"]*)?['"]/

describe('no direct zustand import (M00 D4)', () => {
  it('no file in frontend/src imports zustand', () => {
    const files = sourceFiles(SRC)
    expect(files.length).toBeGreaterThan(10)
    const offenders = files
      .filter((path) => ZUSTAND_IMPORT.test(readFileSync(path, 'utf8')))
      .map((path) => relative(FRONTEND, path).split(sep).join('/'))
    expect(offenders).toEqual([])
  })

  it('ESLint reports an import of zustand or a zustand subpath in app code', async () => {
    const eslint = new ESLint({ cwd: FRONTEND })
    // An existing file path, so the type-aware rules find it in the project;
    // the text replaces its content for this check only.
    const filePath = join(SRC, 'canvas', 'ids.ts')
    const code = [
      "import { create } from 'zustand'",
      "import { shallow } from 'zustand/shallow'",
      'export const used = [create, shallow]',
      '',
    ].join('\n')

    const results = await eslint.lintText(code, { filePath })
    expect(results).toHaveLength(1)

    const restricted = results[0].messages.filter(
      (message) => message.ruleId === 'no-restricted-imports',
    )
    expect(restricted.map((message) => message.line)).toEqual([1, 2])
  }, 60_000)
})
