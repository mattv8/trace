import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { AgentStrip } from './AgentStrip'
import type { AgentStripProps } from './AgentStrip'

const clients: AgentStripProps['clients'] = [
  { id: 'claude-desktop', label: 'Claude Desktop' },
  { id: 'claude-code', label: 'Claude Code' },
  { id: 'cursor', label: 'Cursor' },
  { id: 'chatgpt', label: 'ChatGPT' },
  { id: 'cline', label: 'Cline' },
  { id: 'continue', label: 'Continue' },
  { id: 'opencode', label: 'OpenCode' },
  { id: 'codex', label: 'Codex' },
]
const props: AgentStripProps = { clients, selected: null, guideId: 'agent-guide', onToggle: () => {}, onSelect: () => {} }
const render = (changes: Partial<AgentStripProps> = {}) => renderToStaticMarkup(createElement(AgentStrip, { ...props, ...changes }))

test('renders ordered clients with accessible controls and icons', () => {
  const html = render()
  expect(html).toContain('<section id="onboarding-strip" aria-label="Connect your agent">')
  expect(html).toContain('id="onboarding-clients" role="group" aria-label="Agent"')
  expect(html).toContain('Connect your agent to build')
  expect([...html.matchAll(/data-client="([^"]+)"/g)].map(match => match[1])).toEqual(clients.map(client => client.id))
  for (const client of clients) {
    expect(html).toContain(`data-client="${client.id}" aria-pressed="false" title="Set up ${client.label}" aria-label="Set up ${client.label}"`)
  }
  expect(html.match(/<svg\b[^>]*aria-hidden="true"/g)).toHaveLength(clients.length)
  expect(html).toContain('aria-expanded="false"')
  expect(html).not.toContain('aria-controls=')
})

test('reflects the selected client and its guide', () => {
  const html = render({ selected: 'continue' })
  expect(html).toContain('aria-expanded="true" aria-controls="agent-guide"')
  expect(html).toContain('data-client="continue" aria-pressed="true"')
  expect(html.match(/aria-pressed="true"/g)).toHaveLength(1)
  expect(html.match(/aria-pressed="false"/g)).toHaveLength(clients.length - 1)
})
