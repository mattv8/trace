import { useEffect, useState } from 'react'
import type { createApi } from './api'
import type { FirmwareQualification } from './firmwareLive'
import { currentRevision } from './package'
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

/** The requested revision is the project's latest one; only then may a package be built. */
export function isLatestRevision(project: Project, requestedRevision: string): boolean {
  return requestedRevision === project.revision && project.revision === currentRevision(project)
}
