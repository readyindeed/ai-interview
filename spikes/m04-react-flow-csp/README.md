# React Flow 13 under the production CSP (M04-T02, REA-26)

This is a throwaway, isolated npm project, and the app never imports it (M00 D1, M04 D2). It checks one
question before any app code depends on React Flow: does `@xyflow/react` 13 work under the **unchanged**
M00 D7 Content-Security-Policy, with the app's React and TypeScript versions, and without outbound
requests? Decisions: M04 D1 (graph library) and D15 (CSP spike).

## Verdict

**Pass on 2026-12-06.** `@xyflow/react` 13.0.3 passed every check:

- no CSP violation;
- no request to another origin;
- the strict type check passed;
- the static scan was clean.

The M00 D7 CSP can stay as it is (D15). The 12.12.1 fallback was not needed and was not tried.

## What is checked

| Check | How | Result |
|---|---|---|
| Exact M00 D7 headers | `server.mjs` serves the `vite build` output with the three D7 headers. The test reads the CSP from `backend/app/security/headers.py`, so the two cannot drift. | Equal |
| Zero CSP violations | Playwright, Chromium. A `securitypolicyviolation` listener is added with `addInitScript`, before any page script runs. Then the test drives the editor: add node, drag, connect two handles, wheel zoom, Zoom In button, pan, Fit View button, edge label edit, delete node. | 0 violations, 0 page errors, 0 console errors |
| The listener works | Positive control: the test adds an inline `<style>` element and calls `setAttribute('style', …)`. It expects exactly `style-src-elem` and `style-src-attr` violations. | Both caught |
| Zero outbound requests | Every `request` and `websocket` event is recorded. Any origin other than the test server fails the test. | 3 requests, all to `http://127.0.0.1:4317`: `/`, one JS file and one CSS file |
| Type check | `tsc -b` on TypeScript 6.0.3. The app project has `strict: true` and `skipLibCheck: false`, so React Flow's and d3's `.d.ts` files are checked too (the app frontend skips them). | Pass |
| D1 static scan | `scan-bundle.mjs` (see below) | Clean |

The production CSP under test:

```
default-src 'self'; img-src 'self' data:; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'
```

Dev mode is not covered: there, Vite serves the page and the CSP header is not applied (D15).

## Versions and publish dates (7-day rule)

The packages were installed on 2026-12-06 with `npm install --before=2026-11-29`. npm therefore picked
only versions published at least 7 days earlier, for transitive packages too. Every direct package is
pinned to an exact version. `package-lock.json` is committed with integrity hashes. `npm audit` reports 0
vulnerabilities.

| Package | Version | Published | License | Note |
|---|---|---|---|---|
| `@xyflow/react` | 13.0.3 | 2026-11-23 | MIT | Latest 13.0.x and npm `latest` (D1) |
| `@xyflow/system` | 1.0.1 | 2026-11-23 | MIT | Exact dependency of 13.0.3 |
| `zustand` | 5.1.0 | 2026-11-06 | MIT | Transitive only. App code must not import it (D1). |
| `classcat` | 5.0.5 | 2024-04-02 | MIT | |
| `react-compiler-runtime` | 1.0.0 | 2025-10-07 | MIT | |
| `d3-drag`, `d3-zoom`, `d3-selection` | 3.0.1 | 2026-11-03 | ISC | |
| `d3-interpolate`, `d3-dispatch`, `d3-timer`, `d3-transition` | 3.0.2 | 2026-11-03 | ISC | |
| `d3-color` | 3.1.1 | 2026-11-03 | ISC | |
| `d3-ease` | 3.0.2 | 2026-11-03 | **BSD-3-Clause** | Not in D1's list (it comes in through `d3-transition`). Record it in the license review. |
| `@types/d3-*` (6 packages) | various | 2023-11-07 to 2026-11-24 | MIT | Pulled in by `@xyflow/system` |
| `react`, `react-dom` | 19.3.1 | 2026-10-14 | MIT | Same as `frontend/` |
| `typescript` | 6.0.3 | 2026-04-16 | Apache-2.0 | Same as `frontend/` |
| `vite` | 8.3.8 | 2026-11-11 | MIT | Same as `frontend/` (M00 D4 amendment, not 8.4) |
| `@vitejs/plugin-react` | 6.3.0 | 2026-11-09 | MIT | Same as `frontend/` |
| `@playwright/test` | 1.65.1 | 2026-11-13 | Apache-2.0 | Same as `frontend/`. 1.65.2 (2026-12-01) is younger than 7 days. |
| `@types/react`, `@types/react-dom` | 19.3.0 | 2026-09-09 | MIT | Same as `frontend/` |
| `@types/node` | 26.6.6 | 2026-10-28 | MIT | Same as `frontend/` |

Every other locked package has the same version as in `frontend/package-lock.json`, except `postcss`:
8.5.34 here (published 2026-11-27), 8.5.33 there. The only package with an install script is the
optional, macOS-only `fsevents`, the same as in `frontend/`.

## Commands and results (Windows 11, Node 26.13.1, npm 12.2.0, 2026-12-06)

From this folder:

```sh
npm ci                        # downloads packages; installation, not runtime traffic
npm audit                     # found 0 vulnerabilities
npm run typecheck             # tsc -b: exit 0
npm run build                 # tsc -b && vite build: exit 0
npm run scan                  # static scan: exit 0, "OK: no D1 pattern ..."
npx playwright install chromium   # once, if the browser is missing
npm test                      # playwright test: 3 passed
```

`npm test` starts `server.mjs` itself (Playwright `webServer`) on `127.0.0.1:4317`. It needs a build
first; the server exits if `dist/` is missing. `npx playwright test --repeat-each=5` also passed:
15 of 15.

## Static scan (D1)

`scan-bundle.mjs` reads code; it runs nothing. It looks for the following patterns:

- D1's list: `fetch(`, `XMLHttpRequest`, `sendBeacon`, `createElement('style')`, `cssText`,
  `setAttribute('style'…)`;
- extras: `WebSocket`, `EventSource`, `insertRule`, `adoptedStyleSheets`.

It also lists every URL literal.

- **React Flow and its runtime dependencies** (`@xyflow/react`, `@xyflow/system`, `zustand`,
  `classcat`, `react-compiler-runtime`, the nine `d3-*` packages): **no hit**. A hit would fail the
  script. The URLs are XML namespace strings, d3 homepage comments, and `reactflow.dev` links used in
  console warnings and in the attribution.
- **Built bundle** (review only; it also contains React DOM and Vite's runtime). There are two hits, and
  neither comes from React Flow:
  - `fetch(` is Vite's modulepreload polyfill. It fetches `<link rel="modulepreload">` URLs, which are
    same-origin build assets.
  - `createElement("style")` is React DOM 19's resource hoisting for a `<style href precedence>`
    element. That code runs only if app code renders such an element. The spike does not, and the
    app must not, because `style-src 'self'` blocks it (the positive control shows the block).

## Findings for the editor task (REA-55)

1. **The attribution href differs from D1.** In production, 13.0.3 renders
   `<a href="https://reactflow.dev?utm_source=attribution" target="_blank" rel="noopener noreferrer">`.
   D1 names only `https://reactflow.dev`. It is a plain link and loads nothing; the request check
   confirms that. It stays visible (D1).
2. **Inline styles through React props are fine.** React Flow positions nodes, edges, the viewport and
   edge labels with React `style` props and d3 `selection.style()`. Both write through the CSSOM, which
   `style-src` does not block. The spike's own edge label uses the same pattern, with no violation.
3. **Edge label editing needs `stopPropagation`.** `EdgeLabelRenderer` renders through a portal, but
   React events still bubble through the React tree to the edge. Without `stopPropagation` on the
   label's `onClick` and `onDoubleClick`, the edge selects and focuses itself, which blurs the label
   input.
4. **`fitView` zooms a small graph to `maxZoom`** (default 2). With two nodes the editor opens at
   scale 2, and Zoom In is disabled. The editor may want `fitViewOptions={{ maxZoom: 1 }}`.
5. **Package shape.** 13.0.3 ships one ESM file (`dist/index.js`), one `index.d.ts` and the CSS files
   `style.css`, `base.css` and `xy-theme.css`. It has no `dist/esm` or UMD build. The stylesheet import
   `@xyflow/react/dist/style.css` works and is emitted as a self-hosted CSS file (D1). The build warns
   that the module-level `"use no memo"` directive in `react-compiler-runtime` may not be preserved
   when bundling. The build still succeeds.

## Not covered

- Browsers other than Chromium; the app's e2e tests are Chromium-only too.
- Development mode (D15).
- React Flow parts the spike does not render: `MiniMap`, `NodeResizer`, `NodeToolbar`, `EdgeToolbar`.
  If the editor adds one of them, its CSP behavior is unverified until a test covers it.
