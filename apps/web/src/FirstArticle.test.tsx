import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { FirstArticle } from './FirstArticle'
import { createTestPage, FakeNode } from './reactTestPage'
import type { createApi } from './api'
import type { FirstArticle as Approval } from './types'

const record: Approval = {
  revision: 'r', fingerprint: 'f', can_approve: true, approved_by: null, approved_at: null,
  deferred: [{ id: 'scope', responsible: 'Lee', action: 'Measure output', limit: '3 V' }],
}

describe('first article approval', () => {
  let page: ReturnType<typeof createTestPage>
  let root: Root
  beforeEach(() => {
    page = createTestPage()
    for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
    root = createRoot(page.place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await page.someTasks(); vi.unstubAllGlobals() })

  it('shows the deferral and requires confirmation before approval', async () => {
    const onApproval = vi.fn()
    const approve = vi.fn().mockResolvedValue({ ...record, approved_by: 'Lee', approved_at: 'now' })
    const api = { firstArticle: vi.fn().mockResolvedValue(record), approveFirstArticle: approve } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onApproval={onApproval} />)
    await page.someTasks()
    expect(page.place.text).toContain('Measure output')
    expect(page.place.text).toContain('3 V')
    expect(onApproval).toHaveBeenLastCalledWith(false)
    page.press('Review approval…')
    await page.someTasks()
    expect(approve).not.toHaveBeenCalled()
    page.press('Approve first article')
    await page.someTasks()
    expect(approve).toHaveBeenCalledWith('board', 'r', 'f')
    expect(onApproval).toHaveBeenLastCalledWith(true)
  })

  it('does not offer approval to a viewer or non-owner', async () => {
    const api = { firstArticle: vi.fn().mockResolvedValue({ ...record, can_approve: false }) } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly onApproval={vi.fn()} />)
    await page.someTasks()
    expect(page.place.text).not.toContain('Review approval…')
  })

  it('returns focus after cancelling and hides Cancel while approval is pending', async () => {
    let finish!: (value: Approval) => void
    const focus = vi.spyOn(FakeNode.prototype, 'focus')
    const api = { firstArticle: vi.fn().mockResolvedValue(record), approveFirstArticle: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve })) } as unknown as ReturnType<typeof createApi>
    const onApproved = vi.fn()
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onApproval={vi.fn()} onApproved={onApproved} />)
    await page.someTasks()
    page.press('Review approval…')
    await page.someTasks()
    page.press('Cancel')
    await page.someTasks()
    expect(focus.mock.instances.at(-1)).toBe(page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Review approval…'))
    page.press('Review approval…')
    await page.someTasks()
    const confirm = page.place.all().find(node => (node.handlers?.id as unknown) === 'package-first-article-confirm')!
    confirm.handlers.onKeyDown({ key: 'Escape', stopPropagation: () => undefined })
    await page.someTasks()
    expect(focus.mock.instances.at(-1)).toBe(page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'Review approval…'))
    page.press('Review approval…')
    await page.someTasks()
    page.press('Approve first article')
    await page.someTasks()
    expect(page.place.text).not.toContain('Cancel')
    finish({ ...record, approved_by: 'Lee', approved_at: 'now' })
    await page.someTasks()
    expect(onApproved).toHaveBeenCalledOnce()
    focus.mockRestore()
  })

  it('shows an approval error and reloads the review on retry', async () => {
    const firstArticle = vi.fn().mockResolvedValue(record)
    const api = { firstArticle, approveFirstArticle: vi.fn().mockRejectedValue(new Error('Revision changed')) } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onApproval={vi.fn()} />)
    await page.someTasks()
    page.press('Review approval…')
    await page.someTasks()
    page.press('Approve first article')
    await page.someTasks()
    const error = page.place.all().find(node => (node.handlers?.id as unknown) === 'package-first-article-error')
    expect(error?.text).toContain('Revision changed')
    page.press('Retry')
    await page.someTasks()
    expect(firstArticle).toHaveBeenCalledTimes(2)
    expect(page.place.text).toContain('Review approval…')
  })

  it('ignores a stale approval response after revision changes', async () => {
    let finish!: (value: typeof record & { approved_by: string; approved_at: string }) => void
    const onApproval = vi.fn()
    const api = { firstArticle: vi.fn().mockImplementation((_name, revision) => Promise.resolve({ ...record, revision })), approveFirstArticle: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve })) } as unknown as ReturnType<typeof createApi>
    const show = (revision: string) => root.render(<FirstArticle api={api} project="board" revision={revision} current readOnly={false} onApproval={onApproval} />)
    show('r')
    await page.someTasks()
    page.press('Review approval…')
    await page.someTasks()
    page.press('Approve first article')
    show('r2')
    await page.someTasks()
    finish({ ...record, approved_by: 'Lee', approved_at: 'now' })
    await page.someTasks()
    expect(onApproval).toHaveBeenLastCalledWith(false)
    expect(page.place.text).not.toContain('Approved by Lee')
  })
})
