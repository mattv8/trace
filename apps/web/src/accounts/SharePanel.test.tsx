import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test, vi } from 'vitest'
import { friendlyShareError, SharePanel } from './SharePanel'
import { ArchivedPanel } from './ArchivedPanel'
import { useResource } from './shared'

vi.mock('./shared', async importOriginal => {
  const actual = await importOriginal<typeof import('./shared')>()
  return { ...actual, useResource: vi.fn(actual.useResource) }
})

const renderShare = () => renderToStaticMarkup(createElement(SharePanel, { name: 'bench', onClose: () => {}, onChanged: () => {}, onArchived: () => {} }))

test('share panel names the project and loads its members', () => {
  const html = renderShare()
  for (const id of ['share-panel', 'share-members', 'share-invite', 'share-form', 'share-archive']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('Share bench')
  expect(html).toContain('Loading members')
  expect(html).toContain('Archive project')
  expect(html).toContain('aria-label="Archive project bench"')
  expect(html).toContain('Only you, the owner, can change access.')
  expect(html.indexOf('id="share-form"')).toBeGreaterThan(html.indexOf('id="share-members"'))
  expect(html.indexOf('id="share-form"')).toBeLessThan(html.indexOf('id="share-archive"'))
})

test('share errors explain account and owner constraints', () => {
  expect(friendlyShareError('User not found')).toBe('No active Trace account uses this email. Ask an administrator to invite them first.')
  expect(friendlyShareError('Owner cannot be a member')).toBe('You already own this project.')
  expect(friendlyShareError('Other error')).toBe('Other error')
})

test('member records give remove actions a unique accessible name', () => {
  vi.mocked(useResource).mockReturnValueOnce({
    data: [{ user_id: 'member-1', email: 'member@example.com', display_name: 'Member', role: 'viewer' }],
    error: null, loading: false, reload: () => {},
  })
  const html = renderShare()
  expect(html).toContain('data-member-id="member-1"')
  expect(html).toContain('aria-label="Access for member@example.com"')
  expect(html).toContain('aria-label="Remove member@example.com"')
})

test('archived page offers a restore action', () => {
  const html = renderToStaticMarkup(createElement(ArchivedPanel, { name: 'bench', onClose: () => {}, onRestored: () => {} }))
  expect(html).toContain('id="share-archived-state"')
  expect(html).toContain('bench is archived')
  expect(html).toContain('Hidden from everyone')
  expect(html).toContain('Restore')
  expect(html).toMatch(/class="panel-header">.*?<\/div><button[^>]*>Restore<\/button><\/div>/)
})
