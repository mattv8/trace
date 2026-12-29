import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { LogoMark } from './LogoMark'
import { MetaRow } from './MetaRow'
import { canWriteProject, effectivePreviewState, emptyFilterMessage, matchesProjectFilter, modifiedLabel, projectAccessLabel, projectFilterCounts, projectOwnerLabel, sortProjects, statusPills, type ProjectFilter, type QueuedHomeRender, type StatusPill } from './projectHome'
import { useTheme } from './theme'
import type { ProjectPreview, ProjectSummary } from './types'
import './ProjectHome.css'

type PreviewFile = NonNullable<ProjectPreview['file']>
type LoadPreview = (name: string, jobId: string, file: PreviewFile) => Promise<Blob>
interface Props { projects: ProjectSummary[]; load: LoadPreview; focusName: string; focusOnMount?: boolean; onFocusConsumed?: () => void; notice?: string; noticeTone?: 'warning' | 'info'; hidden?: boolean; accountMode?: boolean; onUpdateRender?: (project: ProjectSummary) => void; startingRenders?: Readonly<Record<string, boolean>>; queuedRenders?: Readonly<Record<string, QueuedHomeRender>>; renderErrors?: Readonly<Record<string, string>>; renderAnnouncement?: string; unreachable?: boolean }

function RefreshIcon() {
  return <svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M16.5 8A6.5 6.5 0 0 0 5.4 5.4L3 8m0-4v4h4M3.5 12a6.5 6.5 0 0 0 11.1 2.6L17 12m0 4v-4h-4" /></svg>
}

const filters: { key: ProjectFilter; label: string }[] = [
  { key: 'all', label: 'All' }, { key: 'mine', label: 'Mine' },
  { key: 'shared', label: 'Shared with me' }, { key: 'workspace', label: 'All members' },
]

class PreviewQueue {
  private active = 0
  private pending: Array<() => void> = []

  add(work: () => Promise<void>): () => void {
    let cancelled = false
    const start = () => {
      if (cancelled) return
      this.active++
      void Promise.resolve().then(work).finally(() => {
        this.active--
        this.next()
      })
    }
    this.pending.push(start)
    this.next()
    return () => { cancelled = true }
  }

  private next() {
    while (this.active < 4 && this.pending.length) this.pending.shift()?.()
  }
}

function ProjectCard({ project, load, queue, accountMode, starting, queued, renderError, unreachable, onUpdateRender }: { project: ProjectSummary; load: React.RefObject<LoadPreview>; queue: PreviewQueue; accountMode?: boolean; starting?: boolean; queued?: QueuedHomeRender; renderError?: string; unreachable?: boolean; onUpdateRender?: (project: ProjectSummary) => void }) {
  const card = useRef<HTMLLIElement>(null)
  const linkRef = useRef<HTMLAnchorElement>(null)
  const renderButtonFocused = useRef(false)
  const [near, setNear] = useState(false)
  const [image, setImage] = useState<{ key: string; url: string | null } | null>(null)
  const preview = project.preview
  const file = preview?.file
  const jobId = preview?.job_id
  const key = JSON.stringify([project.name, jobId, file])

  useEffect(() => {
    const element = card.current
    if (!element) return
    if (typeof IntersectionObserver === 'undefined') {
      setNear(true)
      return
    }
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        setNear(true)
        observer.disconnect()
      }
    }, { rootMargin: '200px' })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!near || !file || !jobId) return
    let live = true
    let url: string | null = null
    const cancel = queue.add(async () => {
      try {
        const blob = await load.current(project.name, jobId, file)
        if (!live) return
        url = URL.createObjectURL(blob)
        setImage({ key, url })
      } catch {
        if (live) setImage({ key, url: null })
      }
    })
    return () => {
      live = false
      cancel()
      if (url) URL.revokeObjectURL(url)
    }
  }, [near, project.name, jobId, file, key, load, queue])

  const currentImage = image?.key === key ? image : null
  const effectiveState = effectivePreviewState(project, !!starting, queued)
  const noImageText = currentImage?.url === null ? 'Preview unavailable'
    : effectiveState === 'rendering' && !file ? 'Rendering preview…'
      : effectiveState === 'failed' && !file ? 'Preview unavailable'
        : !file || !jobId ? 'No preview yet' : ''
  const validDate = project.modified_at && Number.isFinite(Date.parse(project.modified_at))
  const pills = statusPills(project, { starting: !!starting, queued })
  const canWrite = canWriteProject(project)
  const isRenderButton = (pill: StatusPill) => pill.kind === 'render-status' && canWrite && !!onUpdateRender
  const hasRenderButton = pills.some(isRenderButton)
  const hadRenderButton = useRef(hasRenderButton)
  useLayoutEffect(() => {
    if (hadRenderButton.current && !hasRenderButton && renderButtonFocused.current) {
      if (document.activeElement === document.body || !document.activeElement) linkRef.current?.focus()
      renderButtonFocused.current = false
    }
    hadRenderButton.current = hasRenderButton
  }, [hasRenderButton])
  const ownerLabel = projectOwnerLabel(project)
  const accessLabel = projectAccessLabel(project)
  return <li className="project-card" data-project-card={project.name} ref={card}>
    <div className="project-preview" data-project-preview={project.name}>
      {currentImage?.url ? (file === 'schematic.svg'
        ? <div className="project-schematic"><img src={currentImage.url} alt="" /></div>
        : <img src={currentImage.url} alt="" />)
        : noImageText && <div className="project-preview-empty"><LogoMark size={32} /><span>{noImageText}</span></div>}
    </div>
    <div className="project-card-text">
      <h3><a ref={linkRef} href={'#/projects/' + encodeURIComponent(project.name)}>{project.name}</a></h3>
      {accountMode && <div className="project-card-meta" data-project-meta={project.name}><MetaRow items={[
        ownerLabel && <span key="owner" data-project-owner>{ownerLabel}</span>,
        <span key="access" data-project-access>{accessLabel}</span>,
      ].filter(Boolean)} /></div>}
      {file === 'schematic.svg' && !pills.some(pill => pill.text === 'Schematic') && <span className="sr-only">Schematic preview</span>}
      {validDate && <time dateTime={project.modified_at!} title={new Date(project.modified_at!).toLocaleString()}>{modifiedLabel(project.modified_at)}</time>}
      {renderError && <p className="project-card-error" role="alert" data-project-render-error={project.name}>{renderError}</p>}
    </div>
    {pills.length > 0 && <div className="project-card-pills" data-project-pills={project.name}>
      {pills.map(pill => {
        const isRendering = pill.renderState === 'rendering'
        const inactive = !pill.actionable || !!unreachable
        if (isRenderButton(pill)) return <button
          key="render-status" type="button" className="project-render-update"
          data-project-render-update={project.name} data-rendering={isRendering ? 'true' : undefined}
          aria-label={isRendering ? `Rendering ${project.name}` : unreachable ? `${pill.text}, can’t reach server` : `${pill.text}, update renders for ${project.name}`}
          title={isRendering ? `Rendering ${project.name}` : unreachable ? 'Can’t reach server' : `Update renders for ${project.name}`}
          aria-disabled={inactive}
          onFocus={() => { renderButtonFocused.current = true }}
          onBlur={event => {
            if (event.relatedTarget !== null) renderButtonFocused.current = false
            else {
              const button = event.currentTarget
              queueMicrotask(() => { if (hadRenderButton.current && document.activeElement !== button) renderButtonFocused.current = false })
            }
          }}
          onClick={() => { if (!inactive) onUpdateRender?.(project) }}
        ><span className="badge" data-status={pill.tone} data-variant="tag">{isRendering ? <><span className="spinner" aria-hidden="true" />Rendering</> : <>{pill.text}<RefreshIcon /></>}</span></button>
        return <span key={pill.kind === 'render-status' ? 'render-status' : pill.text} className="badge" data-status={pill.tone} data-variant="tag">{isRendering && <span className="spinner" aria-hidden="true" />}{pill.text}</span>
      })}
    </div>}
  </li>
}

export function ProjectHome({ projects, load, focusName, focusOnMount = true, onFocusConsumed, notice, noticeTone = 'warning', hidden, accountMode = false, onUpdateRender, startingRenders, queuedRenders, renderErrors, renderAnnouncement, unreachable }: Props) {
  const title = useRef<HTMLHeadingElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const hasShown = useRef(false)
  const loadRef = useRef(load)
  loadRef.current = load
  const queue = useRef(new PreviewQueue()).current
  const { resolved } = useTheme()
  const [filter, setFilter] = useState<ProjectFilter>('all')
  const counts = projectFilterCounts(projects)
  const visible = sortProjects(accountMode ? projects.filter(project => matchesProjectFilter(project, filter)) : projects)

  useEffect(() => {
    if (hidden || hasShown.current) return
    hasShown.current = true
    if (focusOnMount) {
      const target = Array.from(list.current?.querySelectorAll<HTMLLIElement>('[data-project-card]') ?? [])
        .find(card => card.dataset.projectCard === focusName)?.querySelector('a')
      if (target) target.focus({ preventScroll: false })
      else title.current?.focus()
    }
    onFocusConsumed?.()
  }, [hidden, focusOnMount, focusName, onFocusConsumed])

  return <section id="project-home" className="page" data-ground="desk" data-resolved-theme={resolved} hidden={hidden}>
    <div id="project-home-status" className="sr-only" role="status" aria-live="polite">{renderAnnouncement ?? ''}</div>
    <header className="page-header">
      <div>
        <h2 className="page-title sr-only" tabIndex={-1} ref={title}>Projects</h2>
        <p className="page-subtitle">{visible.length} {visible.length === 1 ? 'project' : 'projects'}, most recently modified first</p>
      </div>
      {accountMode && <div id="project-filter" className="segmented project-filter" role="group" aria-label="Show projects">
        {filters.map(({ key, label }) => <button key={key} className="project-filter-btn" type="button" aria-pressed={filter === key} onClick={() => setFilter(key)}>{label} <span className="num project-filter-count">{counts[key]}</span></button>)}
      </div>}
    </header>
    {notice && <div className="banner" data-tone={noticeTone} role="status">{notice}</div>}
    {accountMode && visible.length === 0 ? <div id="project-list-empty" className="empty-state" data-inline>{emptyFilterMessage(filter)}</div> :
    <ul id="project-list" ref={list} role="list">
      {visible.map(project => <ProjectCard key={project.name} project={project} load={loadRef} queue={queue} accountMode={accountMode} starting={startingRenders?.[project.name]} queued={queuedRenders?.[project.name]} renderError={renderErrors?.[project.name]} unreachable={unreachable} onUpdateRender={onUpdateRender} />)}
    </ul>}
  </section>
}
