import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AgentPrompt } from './AgentPrompt'
import { createTestPage } from './reactTestPage'

const prompt = <AgentPrompt target="simulation" name="simulation" text="Fix the run." promptKind="simulation" />

it('offers a secondary copy button beside a closed prompt', () => {
  const html = renderToStaticMarkup(prompt)
  expect(html).toContain('data-agent-prompt="simulation"')
  expect(html).toContain('data-variant="secondary" type="button" data-copy="simulation">Copy prompt<span class="sr-only"> simulation</span>')
  expect(html).toContain('data-prompt-toggle="simulation" aria-expanded="false">Show prompt</button>')
  expect(html).not.toContain('data-variant="primary"')
  expect(html).not.toContain('Fix the run.')
})

describe('the prompt text', () => {
  let page: ReturnType<typeof createTestPage>
  let root: Root
  beforeEach(() => {
    page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })

  it('opens and closes with its button', async () => {
    const toggle = () => page.place.all().find(node => node.handlers?.['data-prompt-toggle'])!.handlers
    const shownPrompt = () => page.place.all().find(node => node.nodeName === 'PRE')
    root.render(prompt)
    await page.someTasks()
    page.press('Show prompt')
    await page.someTasks()
    expect(toggle()['aria-expanded']).toBe(true)
    expect(shownPrompt()?.handlers['data-prompt']).toBe('simulation')
    expect(shownPrompt()?.text).toBe('Fix the run.')
    page.press('Hide prompt')
    await page.someTasks()
    expect(toggle()['aria-expanded']).toBe(false)
    expect(shownPrompt()).toBeUndefined()
  })
})
