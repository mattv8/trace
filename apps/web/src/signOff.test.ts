import { describe, expect, it } from 'vitest'
import { brokenPoints, confirmationText, endsSignOffText, errorPoints, firstBoardPoints, firstBoardText, firstSentence, missingRisks, missingRisksText, pointGroups, pointKey, settledRecords, signedAt, signOffPrompt, whoSignsText } from './signOff'
import type { PackageView } from './package'
import type { RecordPoint, CheckPoint } from './types'

const record: RecordPoint = { kind: 'record', record: 'power', title: 'Power', risk: null, action: null, responsible: null, limit: null, findings: [], signable: false }
const error: CheckPoint = { kind: 'error', code: 'drc', message: 'Short', names: [], ref: null, count: 1, signable: true }
const view = { points: [record, error], evidenceRevision: 'abcdefghijklmnop' } as PackageView

describe('sign-off decisions', () => {
  it('explains that another run withdraws the signed ZIP', () => {
    expect(endsSignOffText({ ...view, signOff: { name: 'Matt', at: '', note: '' } })).toBe("A new run ends Matt's sign-off. The ZIP is withdrawn until the owner signs off again.")
    expect(endsSignOffText(view)).toBe('A new run ends the sign-off. The ZIP is withdrawn until the owner signs off again.')
  })
  it('groups points and shows simulation totals even without open simulation points', () => {
    expect(pointGroups({ points: [record, error], simulation: { passed: 27, cases: 27 } }).map(group => [group.id, group.points.length, group.note])).toEqual([
      ['errors', 1, undefined], ['records', 1, undefined], ['simulation', 0, '27 of 27 cases pass.'],
    ])
  })
  it('writes the approved confirmations and notices', () => {
    expect(confirmationText(view)).toBe('You accept 2 points for revision abcdefghijkl, including 1 error. The ZIP is available right away. A design change or a new run ends the sign-off.')
    expect(missingRisksText(1)).toBe('Your agent has to write the risk of 1 point first.')
    expect(firstBoardText(2)).toBe('This is a first article. Measure these 2 points on the first board before you order more.')
    expect(whoSignsText('Matt')).toBe('Only the project owner, Matt, can sign off.')
  })
  it('asks the agent to address the missing record without signing', () => {
    const prompt = signOffPrompt('garage', [record, error])
    expect(prompt).toContain('garage')
    expect(prompt).toContain('power')
    expect(prompt).toContain('manufacturing_export')
    expect(prompt).toContain('cannot sign off')
  })
  it('selects records and checks and uses stable identities', () => {
    const board: RecordPoint = { ...record, kind: 'built_board', record: 'board', risk: 'damage' }
    const broken: CheckPoint = { ...error, kind: 'broken' }
    const points = [record, board, broken, error]
    expect(missingRisks(points)).toEqual([record])
    expect(firstBoardPoints(points)).toEqual([board])
    expect(brokenPoints(points)).toEqual([broken])
    expect(errorPoints(points)).toEqual([error])
    expect(pointKey(record)).toBe('power')
    expect(pointKey(error)).not.toBe(pointKey({ ...error, ref: 'U1' }))
    expect(pointKey({ ...error, rule_id: 'a' })).not.toBe(pointKey({ ...error, rule_id: 'b' }))
    expect(pointKey({ ...record, benches: ['a'] })).not.toBe(pointKey({ ...record, benches: ['b'] }))
    expect(settledRecords([{ id: 'a', status: 'resolved', text: 'Done.' }, { id: 'power', status: 'resolved', text: 'Old.' }], points).map(item => item.id)).toEqual(['a'])
    expect(firstSentence('First sentence. Second sentence.')).toBe('First sentence.')
  })
  it('handles zero, singular and plural copy', () => {
    expect(confirmationText({ ...view, points: [] })).toBe('Nothing is open at revision abcdefghijkl. The ZIP is available right away. A design change or a new run ends the sign-off.')
    expect(confirmationText({ ...view, points: [error, error] })).toContain('including 2 errors.')
    expect(missingRisksText(2)).toBe('Your agent has to write the risk of 2 points first.')
    expect(firstBoardText(1)).toBe('This is a first article. Measure this point on the first board before you order more.')
    expect(whoSignsText(undefined)).toBe('Only the project owner can sign off.')
  })
  it('formats valid sign-off times locally and preserves invalid ones', () => {
    const iso = '2026-12-28T21:22:00+00:00'
    expect(signedAt(iso)).toBe(new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }))
    expect(signedAt('not a date')).toBe('not a date')
  })
})
