import js from '@eslint/js'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import { defineConfig, globalIgnores } from 'eslint/config'
import tseslint from 'typescript-eslint'

export default defineConfig([
  globalIgnores(['dist', 'test-results', 'playwright-report']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      // Type-aware rules: they use the TypeScript project to find bugs such as
      // unhandled promises, which syntax-only rules cannot see.
      tseslint.configs.strictTypeChecked,
      tseslint.configs.stylisticTypeChecked,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      // M00 D4 (no state library), M04 D1: React Flow uses zustand
      // internally, which is accepted; app code never imports it directly.
      'no-restricted-imports': [
        'error',
        {
          paths: [
            {
              name: 'zustand',
              message: 'No state library in app code (M00 D4, M04 D1).',
            },
          ],
          patterns: [
            {
              group: ['zustand/*'],
              message: 'No state library in app code (M00 D4, M04 D1).',
            },
          ],
        },
      ],
    },
  },
])
