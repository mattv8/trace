import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { FirstArticle, useFirstArticleState } from './FirstArticle'
import { createTestPage, FakeNode } from './reactTestPage'
import type { createApi } from './api'
import type { FirstArticle as Approval, Project } from './types'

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
    const onStateChange = vi.fn()
    const approve = vi.fn().mockResolvedValue({ ...record, approved_by: 'Lee', approved_at: 'now' })
    const api = { firstArticle: vi.fn().mockResolvedValue(record), approveFirstArticle: approve } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onStateChange={onStateChange} />)
    await page.someTasks()
    expect(page.place.text).toContain('Measure output')
    expect(page.place.text).toContain('3 V')
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: true, approved: false })
    page.press('Review approval…')
    await page.someTasks()
    expect(approve).not.toHaveBeenCalled()
    page.press('Approve prototype build')
    await page.someTasks()
    expect(approve).toHaveBeenCalledWith('board', 'r', 'f')
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: true, approved: true })
  })

  it('reports the approval state only while it is needed', async () => {
    const project = { name: 'board', revision: 'r' } as Project
    const firstArticle = vi.fn().mockResolvedValueOnce(record).mockResolvedValueOnce({ ...record, approved_by: 'Lee', approved_at: 'now' }).mockRejectedValue(new Error('Offline'))
    const api = { firstArticle } as unknown as ReturnType<typeof createApi>
    const renders: string[] = []
    const State = ({ enabled }: { enabled: boolean }) => {
      const state = JSON.stringify(useFirstArticleState(project, api, enabled).state)
      renders.push(state)
      return <p>{state}</p>
    }
    const show = async (enabled: boolean) => { root.render(<State enabled={enabled} />); await page.someTasks(); return page.place.text }
    expect(await show(false)).toBe('null')
    expect(firstArticle).not.toHaveBeenCalled()
    expect(await show(true)).toBe('{"requiresApproval":true,"approved":false}')
    await show(false)
    expect(await show(true)).toBe('{"requiresApproval":true,"approved":true}')
    renders.length = 0
    await show(false)
    expect(await show(true)).toBe('{"requiresApproval":false,"approved":false}')
    expect(renders).not.toContain('{"requiresApproval":true,"approved":true}')
  })

  it('reads the approval state again on request', async () => {
    const project = { name: 'board', revision: 'r' } as Project
    const firstArticle = vi.fn().mockResolvedValueOnce({ ...record, approved_by: 'Lee', approved_at: 'now' }).mockResolvedValue(record)
    const api = { firstArticle } as unknown as ReturnType<typeof createApi>
    const State = () => {
      const { state, reload } = useFirstArticleState(project, api, true)
      return <><p>{String(state?.approved)}</p><button onClick={reload}>Reload</button></>
    }
    root.render(<State />)
    await page.someTasks()
    expect(page.place.text).toContain('true')
    page.press('Reload')
    await page.someTasks()
    expect(page.place.text).toContain('false')
    expect(firstArticle).toHaveBeenCalledTimes(2)
  })

  it('shows nothing and asks for no approval when no check needs the built board', async () => {
    const onStateChange = vi.fn()
    const api = { firstArticle: vi.fn().mockResolvedValue({ ...record, deferred: [], exploratory: ['J1: boundary port'] }) } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onStateChange={onStateChange} />)
    await page.someTasks()
    expect(page.place.text).toBe('')
    expect(onStateChange).toHaveBeenCalledExactlyOnceWith({ requiresApproval: false, approved: false })
  })

  it('reports the requirement, the approval and a refused approval', async () => {
    const onStateChange = vi.fn()
    const approveFirstArticle = vi.fn().mockRejectedValueOnce(new Error('Changed')).mockResolvedValue({ ...record, approved_by: 'Lee', approved_at: 'now' })
    const api = { firstArticle: vi.fn().mockResolvedValue({ ...record, deferred: [], exploratory: ['buck: missing characterization'] }), approveFirstArticle } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onStateChange={onStateChange} />)
    await page.someTasks()
    expect(page.place.text).toContain('Post-build bench checks')
    expect(page.place.text).toContain('buck: missing characterization')
    const approve = async () => {
      page.press('Review approval…')
      await page.someTasks()
      expect(page.place.text).toContain('production still requires the measurements')
      page.press('Approve prototype build')
      await page.someTasks()
    }
    await approve()
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: true, approved: false })
    page.press('Retry')
    await page.someTasks()
    await approve()
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: true, approved: true })
  })

  it('keeps the requirement that an approval answer leaves out', async () => {
    const onStateChange = vi.fn()
    const required = { ...record, deferred: [], requires_first_article: true }
    const approveFirstArticle = vi.fn().mockResolvedValue({ ...record, deferred: [], approved_by: 'Lee', approved_at: 'now' })
    const api = { firstArticle: vi.fn().mockResolvedValue(required), approveFirstArticle } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onStateChange={onStateChange} />)
    await page.someTasks()
    page.press('Review approval…')
    await page.someTasks()
    page.press('Approve prototype build')
    await page.someTasks()
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: true, approved: true })
    expect(page.place.text).toContain('Approved by Lee')
  })

  it('does not lock the build when the record cannot be loaded', async () => {
    const onStateChange = vi.fn()
    const api = { firstArticle: vi.fn().mockRejectedValue(new Error('Offline')) } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onStateChange={onStateChange} />)
    await page.someTasks()
    expect(page.place.text).toContain('Offline')
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: false, approved: false })
  })

  it('does not offer approval to a viewer or non-owner', async () => {
    const api = { firstArticle: vi.fn().mockResolvedValue({ ...record, can_approve: false }) } as unknown as ReturnType<typeof createApi>
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly />)
    await page.someTasks()
    expect(page.place.text).not.toContain('Review approval…')
  })

  it('returns focus after cancelling and hides Cancel while approval is pending', async () => {
    let finish!: (value: Approval) => void
    const focus = vi.spyOn(FakeNode.prototype, 'focus')
    const api = { firstArticle: vi.fn().mockResolvedValue(record), approveFirstArticle: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve })) } as unknown as ReturnType<typeof createApi>
    const onApproved = vi.fn()
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} onApproved={onApproved} />)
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
    page.press('Approve prototype build')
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
    root.render(<FirstArticle api={api} project="board" revision="r" current readOnly={false} />)
    await page.someTasks()
    page.press('Review approval…')
    await page.someTasks()
    page.press('Approve prototype build')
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
    const onStateChange = vi.fn()
    const api = { firstArticle: vi.fn().mockImplementation((_name, revision) => Promise.resolve({ ...record, revision })), approveFirstArticle: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve })) } as unknown as ReturnType<typeof createApi>
    const show = (revision: string) => root.render(<FirstArticle api={api} project="board" revision={revision} current readOnly={false} onStateChange={onStateChange} />)
    show('r')
    await page.someTasks()
    page.press('Review approval…')
    await page.someTasks()
    page.press('Approve prototype build')
    show('r2')
    await page.someTasks()
    finish({ ...record, approved_by: 'Lee', approved_at: 'now' })
    await page.someTasks()
    expect(onStateChange).toHaveBeenLastCalledWith({ requiresApproval: true, approved: false })
    expect(page.place.text).not.toContain('Approved by Lee')
  })
})
