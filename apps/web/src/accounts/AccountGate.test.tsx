import { expect, test } from 'vitest'
import { githubCallbackState, githubAccountReturn, signInSubtitle } from './AccountGate'

test('recognizes only known unauthenticated callback states', () => {
  expect(githubCallbackState('?github=waiting')).toBe('waiting')
  expect(githubCallbackState('?github=rejected')).toBe('rejected')
  expect(githubCallbackState('?github=conflict')).toBe('conflict')
  expect(githubCallbackState('?github=error')).toBe('error')
  expect(githubCallbackState('?github=verified')).toBeNull()
  expect(githubCallbackState('?github=anything')).toBeNull()
})

test('authenticated account callbacks open Account, including failures', () => {
  expect(githubAccountReturn('?github=linked')).toBe(true)
  expect(githubAccountReturn('?github=verified')).toBe(true)
  expect(githubAccountReturn('?github=conflict')).toBe(true)
  expect(githubAccountReturn('?github=error')).toBe(true)
  expect(githubAccountReturn('?github=waiting')).toBe(false)
  expect(githubAccountReturn('')).toBe(false)
})

test('sign-in copy describes administrator approval only when GitHub is enabled', () => {
  expect(signInSubtitle(true)).toContain('New accounts need administrator approval.')
  expect(signInSubtitle(false)).toContain('Accounts are invitation only.')
})
