// Test-only browser APIs that React Flow needs and jsdom lacks.
//
// React Flow measures nodes with ResizeObserver and reads the zoom from a
// DOMMatrixReadOnly; jsdom has neither, and its elements have no size. Without
// a size React Flow does not draw edges. This follows the React Flow testing
// guide (https://reactflow.dev/learn/advanced-use/testing). Import it from a
// test file only; the app never imports it.

class ResizeObserverStub {
  private readonly callback: ResizeObserverCallback

  constructor(callback: ResizeObserverCallback) {
    this.callback = callback
  }

  observe(target: Element) {
    this.callback([{ target } as ResizeObserverEntry], this)
  }

  unobserve() {
    // Nothing to stop: the stub reports one size, once.
  }

  disconnect() {
    // As above.
  }
}

class DOMMatrixReadOnlyStub {
  readonly m22: number

  constructor(transform?: string) {
    const scale = /scale\(([0-9.]+)\)/.exec(transform ?? '')?.[1]
    this.m22 = scale === undefined ? 1 : Number(scale)
  }
}

let installed = false

export function installReactFlowJsdom(): void {
  if (installed) return
  installed = true
  globalThis.ResizeObserver = ResizeObserverStub
  globalThis.DOMMatrixReadOnly =
    DOMMatrixReadOnlyStub as unknown as typeof DOMMatrixReadOnly
  // A width and height from the inline style, else 1: enough for React Flow
  // to treat every node as measured.
  Object.defineProperties(HTMLElement.prototype, {
    offsetHeight: {
      get(this: HTMLElement) {
        return Number.parseFloat(this.style.height) || 1
      },
    },
    offsetWidth: {
      get(this: HTMLElement) {
        return Number.parseFloat(this.style.width) || 1
      },
    },
  })
  Object.defineProperty(SVGElement.prototype, 'getBBox', {
    value: () => ({ x: 0, y: 0, width: 0, height: 0 }),
  })
}
