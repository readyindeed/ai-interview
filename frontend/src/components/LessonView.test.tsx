import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LessonView from './LessonView'
import { expectInert, HOSTILE_MARKDOWN } from '../test/hostileContent'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function lesson(markdown: string) {
  return {
    id: 'url-shortener',
    scenario_id: 'url-shortener',
    version: 1,
    title: 'Lesson: short links',
    markdown,
  }
}

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  fetchMock.mockReset()
})

describe('LessonView', () => {
  it('keeps a hostile lesson inert (REA-99)', async () => {
    fetchMock.mockResolvedValue(jsonResponse(lesson(HOSTILE_MARKDOWN)))
    const { container } = render(
      <LessonView scenarioId="url-shortener" onBack={vi.fn()} />,
    )
    expect(await screen.findByText(/Intro/)).toBeTruthy()
    expectInert(container)
  })

  it('loads the lesson of the scenario and renders its Markdown', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        lesson('## Estimate\n\nA **clear** method.\n\n- one\n- two'),
      ),
    )
    render(<LessonView scenarioId="url-shortener" onBack={vi.fn()} />)

    expect(
      await screen.findByRole('heading', { name: 'Lesson: short links' }),
    ).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Estimate' })).toBeTruthy()
    expect(screen.getByText('clear').tagName).toBe('STRONG')
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/scenarios/url-shortener/lesson',
      expect.anything(),
    )
  })

  it('strips scripts and raw HTML from the lesson', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        lesson(
          'Before.\n\n<script>window.pwned = true</script>\n\n' +
            '<img src="https://evil.example/x.png" onerror="alert(1)">\n\n' +
            '<b onclick="alert(1)">bold</b> after.',
        ),
      ),
    )
    const { container } = render(
      <LessonView scenarioId="url-shortener" onBack={vi.fn()} />,
    )
    await screen.findByText(/Before/)

    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('[onclick]')).toBeNull()
    expect(container.querySelector('[onerror]')).toBeNull()
    expect(container.innerHTML).not.toContain('evil.example')
    expect(container.textContent).not.toContain('pwned')
  })

  it('never loads a remote image', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        lesson(
          '![diagram](https://cdn.example/diagram.png)\n\n' +
            '[![badge](https://cdn.example/badge.svg)](https://example.com)\n\n' +
            '![ref][r]\n\n[r]: https://cdn.example/ref.png',
        ),
      ),
    )
    const { container } = render(
      <LessonView scenarioId="url-shortener" onBack={vi.fn()} />,
    )
    await screen.findByRole('heading', { name: 'Lesson: short links' })

    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('[src]')).toBeNull()
    expect(container.querySelector('[srcset]')).toBeNull()
  })

  it('shows an error when the lesson cannot be loaded', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ error: { code: 'scenario_not_found' } }, 404),
    )
    render(<LessonView scenarioId="url-shortener" onBack={vi.fn()} />)
    expect((await screen.findByRole('alert')).textContent).toBe(
      'The lesson could not be loaded.',
    )
  })

  it('goes back to the setup', async () => {
    fetchMock.mockResolvedValue(jsonResponse(lesson('Text.')))
    const onBack = vi.fn()
    render(<LessonView scenarioId="url-shortener" onBack={onBack} />)
    await screen.findByText('Text.')
    fireEvent.click(screen.getByRole('button', { name: 'Back to scenarios' }))
    expect(onBack).toHaveBeenCalledOnce()
  })
})
