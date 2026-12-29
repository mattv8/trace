import { expect, test } from 'vitest'
import { activityActor, activityLabel, activityPaging, activityQuery, mergeActivity, PAGE_SIZE, revealActivity, type AuditEvent } from './activity'

test('activity actor prefers email and identifies command-line events', () => {
  expect(activityActor('owner@example.com', 'cli')).toBe('owner@example.com')
  expect(activityActor(null, 'cli')).toBe('Command line')
  expect(activityActor(null, 'web')).toBe('Unknown account')
})

test('activity labels distinguish unsuccessful sign-ins and preserve unknown actions', () => {
  expect(activityLabel('login', 'success')).toBe('Signed in')
  expect(activityLabel('login', 'denied')).toBe('Sign-in attempt')
  expect(activityLabel('oauth.consent', 'success')).toBe('Answered MCP access request')
  expect(activityLabel('unrecognized', 'success')).toBe('unrecognized')
  expect(activityLabel('project.note.remove', 'success')).toBe('Removed project note')
  expect(activityLabel('job.sign_off', 'success')).toBe('Signed off a package')
})

test('GitHub activity has readable labels and distinguishes failures', () => {
  const actions = [
    'github.login', 'github.verify', 'github.password', 'github.request', 'github.link',
    'github.unlink', 'github.password.remove', 'github.password.set',
    'github.request.approve', 'github.request.reject',
  ]
  for (const action of actions) {
    const success = activityLabel(action, 'success')
    expect(success).not.toBe(action)
    expect(activityLabel(action, 'failure')).not.toBe(success)
  }
})

test('activity query encodes filters and cursors', () => {
  expect(activityQuery('', false)).toBe('/api/admin/audit')
  expect(activityQuery('sign-ins', true, 'a/b')).toBe('/api/admin/audit?category=sign-ins&failures=true&before=a%2Fb')
})

test('activity pages append in order without duplicating ids', () => {
  const event = (id: string): AuditEvent => ({ id, created_at: 0, action: 'login', email: null, source: 'web', outcome: 'success', target_email: null, project: null })
  expect(mergeActivity([event('a')], [event('a'), event('b'), event('b')]).map(row => row.id)).toEqual(['a', 'b'])
})

test('activity reveals loaded rows before fetching older pages', () => {
  expect(PAGE_SIZE).toBe(25)
  expect(activityPaging(25, 100, true)).toBe('reveal')
  expect(revealActivity(25, 100)).toBe(50)
  expect(revealActivity(25, 30)).toBe(30)
  expect(activityPaging(100, 100, true)).toBe('fetch')
  expect(activityPaging(30, 30, false)).toBe('end')
  expect(activityPaging(25, 30, false)).toBe('reveal')
})
