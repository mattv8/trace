import { createElement, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test, vi } from 'vitest'
import { ConfirmAction, CopyButton, InlineConfirm, PageShell, Panel, ResourceStatus, SecretBanner, formatDate, formatTime } from './shared'

test('page and panel expose labelled, focusable headings and panel errors', () => {
  const html = renderToStaticMarkup(createElement(PageShell, {
    id: 'account-panel', title: 'Account', onClose: () => {}, children:
      createElement(Panel, { id: 'password', title: 'Password', error: 'Failed', children: 'Content' }),
  }))
  expect(html).toContain('data-ground="desk"')
  expect(html).toContain('id="account-panel-title" tabindex="-1"')
  expect(html).toContain('id="password-title" tabindex="-1"')
  expect(html).toContain('id="password-error"')
})

test('reload errors remain visible with older data', () => {
  const html = renderToStaticMarkup(createElement(ResourceStatus, {
    label: 'members', resource: { data: [], error: 'Offline', loading: false, reload: () => {} },
  }))
  expect(html).toContain('Offline')
  expect(html).toContain('Retry')
})

test('secret and confirmation expose their initial controls', () => {
  const secret = renderToStaticMarkup(createElement(SecretBanner, {
    secret: { title: 'Token', value: 'example', hint: 'Copy now' },
    secretFor: 'token', copyLabel: 'Copy token', onDismiss: () => {},
  }))
  expect(secret).toContain('data-secret-for="token"')
  expect(secret).toContain('role="group"')
  expect(secret).toContain('aria-label="Token"')
  expect(secret).toContain('aria-label="Copy token"')
  expect(secret).toContain('role="status"')
  expect(secret).toContain('autofocus=""')
  const confirmation = renderToStaticMarkup(createElement(ConfirmAction, {
    label: 'Remove', confirmLabel: 'Confirm remove', consequence: 'Access ends.', subject: 'sam@example.com',
    disabled: false, onConfirm: () => {},
  }))
  expect(confirmation).toContain('aria-label="Remove sam@example.com"')
  expect(confirmation).toContain('>Remove</button>')
  expect(confirmation).not.toContain('Access ends.')
})

test('dates use localized short dates and times without seconds', () => {
  const seconds = 1_800_000_000
  const date = new Date(seconds * 1000)
  expect(formatTime(null)).toBe('Never')
  expect(formatDate(seconds)).toBe(new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric' }).format(date))
  expect(formatTime(seconds)).toBe(new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }).format(date))
})

test('copy and inline confirmation expose customizable controls', () => {
  const copy = renderToStaticMarkup(createElement(CopyButton, { id: 'copy-link', text: 'link', label: 'Copy link', idleText: 'Copy URL' }))
  expect(copy).toContain('id="copy-link"')
  expect(copy).toContain('aria-label="Copy link"')
  expect(copy).toContain('>Copy URL</button>')
  expect(copy).toContain('role="status"')
  const confirm = renderToStaticMarkup(createElement(InlineConfirm, {
    id: 'confirm-remove', confirmLabel: 'Remove', consequence: 'Access ends.',
    subject: 'Sam', disabled: false, onConfirm: () => {}, onCancel: () => {},
  }))
  expect(confirm).toContain('id="confirm-remove" class="confirm-action"')
  expect(confirm).toContain('data-armed="true" role="group" aria-describedby=')
  expect(confirm).toContain('Access ends.')
  expect(confirm).toContain('aria-label="Remove Sam"')
  expect(confirm).toContain('>Cancel</button>')
  const custom = renderToStaticMarkup(createElement(InlineConfirm, {
    confirmLabel: 'Discard', cancelLabel: 'Keep writing', disabled: false, onConfirm: () => {}, onCancel: () => {},
  }))
  expect(custom).toContain('>Keep writing</button>')
  expect(custom).not.toContain('>Cancel</button>')
})

test('non-destructive confirmation keeps both actions focusable while saving', () => {
  const html = renderToStaticMarkup(createElement(InlineConfirm, {
    confirmLabel: 'Sign off', destructive: false, disabled: true, onConfirm: () => {}, onCancel: () => {},
  }))
  expect(html).not.toContain('account-destructive')
  expect(html.match(/aria-disabled="true"/g)).toHaveLength(2)
  expect(html).not.toContain(' disabled=""')
  const destructive = renderToStaticMarkup(createElement(InlineConfirm, {
    confirmLabel: 'Remove', disabled: true, onConfirm: () => {}, onCancel: () => {},
  }))
  expect(destructive.match(/ disabled=""/g)).toHaveLength(1)
  expect(destructive).not.toContain('aria-disabled')
})

test('busy non-destructive confirmation ignores clicks and Escape', () => {
  const confirm = vi.fn()
  const cancel = vi.fn()
  const stopPropagation = vi.fn()
  let tree: ReactElement | undefined
  function Probe() {
    tree = InlineConfirm({ confirmLabel: 'Sign off', destructive: false, disabled: true, onConfirm: confirm, onCancel: cancel })
    return null
  }
  renderToStaticMarkup(createElement(Probe))
  const group = tree as ReactElement<{ onKeyDown: (event: { key: string; stopPropagation: () => void }) => void; children: [unknown, ReactElement<{ children: ReactElement<{ onClick: () => void }>[] }>] }>
  for (const button of group.props.children[1].props.children) button.props.onClick()
  group.props.onKeyDown({ key: 'Escape', stopPropagation })
  expect(stopPropagation).toHaveBeenCalledOnce()
  expect(confirm).not.toHaveBeenCalled()
  expect(cancel).not.toHaveBeenCalled()
})
