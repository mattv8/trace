import { useEffect, useRef, useState } from 'react'
import { LogoMark } from './LogoMark'
import { modifiedLabel, sortProjects, statusPills } from './projectHome'
import { useTheme } from './theme'
import type { ProjectPreview, ProjectSummary } from './types'
import './ProjectHome.css'

type PreviewFile = NonNullable<ProjectPreview['file']>
type LoadPreview = (name: string, jobId: string, file: PreviewFile) => Promise<Blob>
interface Props { projects: ProjectSummary[]; load: LoadPreview; focusName: string; focusOnMount?: boolean; onFocusConsumed?: () => void; notice?: string; hidden?: boolean }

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

function ProjectCard({ project, load, queue }: { project: ProjectSummary; load: React.RefObject<LoadPreview>; queue: PreviewQueue }) {
  const card = useRef<HTMLLIElement>(null)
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
  const noImageText = currentImage?.url === null ? 'Preview unavailable'
    : preview?.state === 'rendering' && !file ? 'Rendering preview…'
      : preview?.state === 'failed' && !file ? 'Preview unavailable'
        : !file || !jobId ? 'No preview yet' : ''
  const validDate = project.modified_at && Number.isFinite(Date.parse(project.modified_at))
  const pills = statusPills(project)
  return <li className="project-card" data-project-card={project.name} ref={card}>
    <div className="project-preview" data-project-preview={project.name}>
      {currentImage?.url ? (file === 'schematic.svg'
        ? <div className="project-schematic"><img src={currentImage.url} alt="" /></div>
        : <img src={currentImage.url} alt="" />)
        : noImageText && <div className="project-preview-empty"><LogoMark size={32} /><span>{noImageText}</span></div>}
    </div>
    <div className="project-card-text">
      <h3><a href={'#/projects/' + encodeURIComponent(project.name)}>{project.name}</a></h3>
      {file === 'schematic.svg' && !pills.some(pill => pill.text === 'Schematic') && <span className="sr-only">Schematic preview</span>}
      {validDate && <time dateTime={project.modified_at!} title={new Date(project.modified_at!).toLocaleString()}>{modifiedLabel(project.modified_at)}</time>}
    </div>
    {pills.length > 0 && <div className="project-card-pills" data-project-pills={project.name}>
      {pills.map(pill => <span key={pill.text} className="badge" data-status={pill.tone}>{pill.text}</span>)}
    </div>}
  </li>
}

export function ProjectHome({ projects, load, focusName, focusOnMount = true, onFocusConsumed, notice, hidden }: Props) {
  const title = useRef<HTMLHeadingElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const loadRef = useRef(load)
  loadRef.current = load
  const queue = useRef(new PreviewQueue()).current
  const { resolved } = useTheme()

  useEffect(() => {
    if (focusOnMount) {
      const target = Array.from(list.current?.querySelectorAll<HTMLLIElement>('[data-project-card]') ?? [])
        .find(card => card.dataset.projectCard === focusName)?.querySelector('a')
      if (target) target.focus({ preventScroll: false })
      else title.current?.focus()
    }
    onFocusConsumed?.()
  // Focus only on entry, not when the project list refreshes.
  }, [])

  return <section id="project-home" className="page" data-resolved-theme={resolved} hidden={hidden}>
    <header className="page-header">
      <div>
        <h2 className="page-title" tabIndex={-1} ref={title}>Projects</h2>
        <p className="page-subtitle">{projects.length} {projects.length === 1 ? 'project' : 'projects'}, most recently modified first</p>
      </div>
    </header>
    {notice && <div className="banner" data-tone="warning" role="status">{notice}</div>}
    <ul id="project-list" ref={list} role="list">
      {sortProjects(projects).map(project => <ProjectCard key={project.name} project={project} load={loadRef} queue={queue} />)}
    </ul>
  </section>
}
