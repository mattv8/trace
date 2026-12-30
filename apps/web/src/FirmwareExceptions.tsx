import { useEffect, useState } from 'react'
import type { createApi } from './api'
import type { FirmwareQualification } from './firmwareLive'
import { currentRevision } from './package'
import { AgentPrompt } from './AgentPrompt'
import { buildFirmwarePrompt } from './checkPrompts'
import type { Project } from './types'

type Row = FirmwareQualification['rows'][number]
type Api = ReturnType<typeof createApi>

function rowIdentity(row: Row): string {
  return JSON.stringify([row.ref, row.scenario, row.image])
}

export function groupFirmwareRows(rows: Row[]): { key: string; rows: Row[] }[] {
  const groups = new Map<string, { key: string; rows: Row[] }>()
  for (const row of rows) {
    const key = rowIdentity(row)
    const existing = groups.get(key)
    if (existing) existing.rows.push(row)
    else groups.set(key, { key, rows: [row] })
  }
  return [...groups.values()]
}

export function pollFirmware(read: () => Promise<void>, interval: number): () => void {
  let active = true
  let timer: ReturnType<typeof setTimeout> | undefined
  const run = async () => {
    try { await read() } catch { /* The read handles its own error state. */ }
    if (active) timer = setTimeout(() => void run(), interval)
  }
  void run()
  return () => { active = false; if (timer !== undefined) clearTimeout(timer) }
}

export function useFirmwareQualification(project: Project | null, api: Api) {
  const [result, setResult] = useState<{ key: string; data: FirmwareQualification } | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const key = JSON.stringify([name, revision, project?.jobs, refresh])

  useEffect(() => {
    let active = true
    if (!name || !revision) return
    const load = async () => {
      try {
        const data = await api.firmwareQualification(name, revision)
        if (active) { setResult({ key, data }); setError('') }
      } catch (err) {
        if (active) { setResult(null); setError(err instanceof Error ? err.message : 'Could not load firmware qualification') }
      }
    }
    const stop = pollFirmware(load, 5000)
    return () => { active = false; stop() }
  }, [api, name, revision, key])

  const qualification = result?.key === key ? result.data : null
  return { qualification, error, reload: () => setRefresh(value => value + 1) }
}

type QualificationState = ReturnType<typeof useFirmwareQualification>

/** The requested revision is the project's latest one; only then may a package be approved or built. */
export function isLatestRevision(project: Project, requestedRevision: string): boolean {
  return requestedRevision === project.revision && project.revision === currentRevision(project)
}

/** The failed firmware runs, which block the package. Every other run is optional and stays in Lab. */
export function FirmwareExceptions({ project, state, onOpenLab }: { project: Project; state: QualificationState; onOpenLab?: () => void }) {
  const { qualification, error, reload } = state
  const failedRows = qualification?.rows.filter(row => row.status === 'fail') ?? []
  if (error) return <section id="package-firmware-qualification">
    <div role="alert"><p><span className="badge" data-status="fail">Error</span> {error}</p><button className="btn" data-variant="secondary" onClick={reload}>Retry</button></div>
  </section>
  if (!failedRows.length) return null
  return <section id="package-firmware-qualification">
    <p id="package-firmware-fail-note" className="muted">Failed tests cannot be excepted; an identical passing test is required to clear a failure.</p>
    <div id="package-firmware-rows" role="list">{groupFirmwareRows(failedRows).map(({ rows, key }) => <FailedRun key={key} hook={key} rows={rows} />)}</div>
    <div id="package-firmware-actions" className="package-blocker-actions">
      {onOpenLab && <button id="package-open-firmware-lab" type="button" className="btn" data-variant="secondary" onClick={onOpenLab}>Open Firmware Lab →</button>}
      <AgentPrompt target="firmware" name="firmware" text={buildFirmwarePrompt(project.name, project.revision, failedRows)} idleLabel="Copy prompt" promptKind="firmware" />
    </div>
  </section>
}

function FailedRun({ hook, rows }: { hook: string; rows: Row[] }) {
  const { ref, scenario, image } = rows[0]
  const counts = new Map<string, number>()
  for (const { detail } of rows) counts.set(detail, (counts.get(detail) ?? 0) + 1)
  return <div className="record-row package-firmware-row" role="listitem" data-firmware-row={hook}>
    <div><strong className="mono">{ref}</strong> <span className="muted">{scenario}</span>
      {image && <p className="mono muted" title={image}>{image.slice(0, 12)}</p>}
    </div>
    <div>
      {[...counts].map(([detail, count]) => <p key={detail} data-firmware-detail={detail}><span className="badge" data-status="fail">Fail</span>{count > 1 && <span> × {count}</span>} {detail}</p>)}
    </div>
  </div>
}
