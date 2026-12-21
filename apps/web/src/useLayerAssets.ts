import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { parseBoard, type BoardGeometry } from './boardGeometry'
import { parseViewBox } from './geometry'
import { adaptSvgForLightGround } from './kicadColors'
import { isEmptyLayer, layerColour, type LayoutLayer, type LayerState } from './layoutView'
import type { LayoutView } from './useLayoutView'
import type { Project } from './types'

export function layerFile(layer: LayoutLayer, fill: boolean): string {
  return fill ? layer.file : layer.noFillFile ?? layer.file
}

type Theme = 'dark' | 'light'
type Loader = (jobId: string, file: string) => Promise<Blob>
type Asset = {
  url: string
  colour?: string
  empty: boolean
  adapted: boolean
  viewBox?: [number, number, number, number]
}
export interface Assets {
  states: Record<string, LayerState>
  assets: Record<string, Asset>
  board?: BoardGeometry
  viewBox: [number, number, number, number]
  adapted: boolean
  retry: (name: string) => void
}
interface AssetProps {
  project: Project
  jobId?: string
  files: string[]
  view: LayoutView
  load: Loader
  resolvedTheme: Theme
}
interface Store {
  identity: string
  texts: Record<string, string>
  failed: string[]
  loading: string[]
  board?: BoardGeometry
}

interface EntryKey { identity: string; theme: Theme }
interface UrlEntry extends EntryKey { asset: Asset }

export function planAssetEntries<T extends EntryKey>(
  entries: Record<string, T>, files: string[], identity: string, theme: Theme,
): { keep: Record<string, T>; add: string[]; drop: T[] } {
  const wanted = new Set(files)
  const keep: Record<string, T> = {}
  const drop: T[] = []
  for (const [file, entry] of Object.entries(entries)) {
    if (wanted.has(file) && entry.identity === identity && entry.theme === theme) keep[file] = entry
    else drop.push(entry)
  }
  return { keep, add: files.filter(file => !keep[file]), drop }
}

function createAsset(text: string, theme: Theme): Asset {
  const adapted = theme === 'light' ? adaptSvgForLightGround(text) : text
  const match = /<svg\b[^>]*\bviewBox\s*=\s*["']([^"']+)["']/i.exec(text)
  return {
    url: URL.createObjectURL(new Blob([adapted], { type: 'image/svg+xml' })),
    colour: layerColour(adapted),
    empty: isEmptyLayer(adapted),
    adapted: adapted !== text,
    viewBox: match ? parseViewBox(match[1]) : undefined,
  }
}

export function useLayerAssets({
  project, jobId, files, view, load, resolvedTheme,
}: AssetProps): Assets {
  const identity = `${project.name}\0${jobId ?? ''}`
  const empty = useMemo<Store>(() => ({
    identity, texts: {}, failed: [], loading: [],
  }), [identity])
  const [store, setStore] = useState<Store>(empty)
  const current = store.identity === identity ? store : empty
  const pending = useRef(new Set<string>())
  const generation = useRef(0)
  const requests = useRef(new Map<string, Promise<string>>())
  const loadText = useCallback((file: string) => {
    const key = `${identity}\0${file}`
    let request = requests.current.get(key)
    if (!request) {
      request = load(jobId!, file).then(blob => blob.text())
      requests.current.set(key, request)
    }
    return request
  }, [identity, jobId, load])

  useEffect(() => {
    const token = ++generation.current
    pending.current = new Set()
    for (const key of requests.current.keys()) {
      if (!key.startsWith(`${identity}\0`)) requests.current.delete(key)
    }
    setStore(previous => previous.identity === identity ? previous : empty)
    if (jobId && files.includes('board.kicad_pcb')) {
      loadText('board.kicad_pcb').then(text => {
        const result = parseBoard(text)
        if (generation.current === token && result.ok) {
          setStore(previous => previous.identity === identity
            ? { ...previous, board: result.board } : previous)
        }
      }).catch(() => {})
    }
    return () => { generation.current++ }
  }, [identity, jobId, loadText, empty])

  const fileKey = view.layers.map(layer => [
    layer.name,
    layerFile(layer, view.fillShown(layer.name)),
    view.isVisible(layer.name) || view.focus === layer.name,
  ].join(':')).join('|')
  useEffect(() => {
    if (!jobId) return
    const token = generation.current
    const priority = (layer: LayoutLayer) =>
      Number(view.isVisible(layer.name) || view.focus === layer.name)
    const ordered = [...view.layers].sort((a, b) => priority(b) - priority(a))
    for (const layer of ordered) {
      if (layer.group === 'inner' && !priority(layer)) continue
      const file = layerFile(layer, view.fillShown(layer.name))
      if (current.texts[file] !== undefined || current.failed.includes(file)
        || pending.current.has(file)) continue
      pending.current.add(file)
      setStore(previous => previous.identity === identity
        ? { ...previous, loading: [...previous.loading, file] } : previous)
      loadText(file).then(text => {
        if (generation.current !== token) return
        pending.current.delete(file)
        setStore(previous => previous.identity === identity ? {
          ...previous,
          texts: { ...previous.texts, [file]: text },
          loading: previous.loading.filter(item => item !== file),
        } : previous)
      }).catch(() => {
        if (generation.current !== token) return
        pending.current.delete(file)
        setStore(previous => previous.identity === identity ? {
          ...previous,
          failed: [...previous.failed, file],
          loading: previous.loading.filter(item => item !== file),
        } : previous)
      })
    }
  }, [identity, jobId, loadText, fileKey, current.texts, current.failed])

  const entriesRef = useRef<Record<string, UrlEntry>>({})
  const retired = useRef<UrlEntry[]>([])
  const [urls, setUrls] = useState<{ identity: string; entries: Record<string, UrlEntry> }>({
    identity: '', entries: {},
  })
  useLayoutEffect(() => {
    const plan = planAssetEntries(
      entriesRef.current, Object.keys(current.texts), identity, resolvedTheme,
    )
    if (!plan.add.length && !plan.drop.length && urls.identity === identity) return
    const entries = { ...plan.keep }
    for (const file of plan.add) {
      entries[file] = {
        identity,
        theme: resolvedTheme,
        asset: createAsset(current.texts[file], resolvedTheme),
      }
    }
    entriesRef.current = entries
    retired.current.push(...plan.drop)
    setUrls({ identity, entries })
  }, [identity, current.texts, resolvedTheme])

  // Retire old URLs only after the render using their replacements has committed.
  useLayoutEffect(() => {
    retired.current.splice(0).forEach(entry => URL.revokeObjectURL(entry.asset.url))
  }, [urls])
  useLayoutEffect(() => () => {
    Object.values(entriesRef.current).forEach(entry => URL.revokeObjectURL(entry.asset.url))
    retired.current.splice(0).forEach(entry => URL.revokeObjectURL(entry.asset.url))
    entriesRef.current = {}
  }, [])

  const retry = useCallback((name: string) => {
    const layer = view.layers.find(item => item.name === name)
    if (!layer) return
    const file = layerFile(layer, view.fillShown(name))
    requests.current.delete(`${identity}\0${file}`)
    setStore(previous => ({
      ...previous, failed: previous.failed.filter(item => item !== file),
    }))
  }, [view, identity])
  return useMemo(() => {
    const entries = urls.identity === identity ? urls.entries : {}
    const states: Record<string, LayerState> = {}
    const assets: Record<string, Asset> = {}
    for (const layer of view.layers) {
      const file = layerFile(layer, view.fillShown(layer.name))
      const asset = entries[file]?.asset ?? entries[layer.file]?.asset
        ?? (layer.noFillFile ? entries[layer.noFillFile]?.asset : undefined)
      if (asset) assets[layer.name] = asset
      const loading = current.loading.includes(file)
        || (current.texts[file] !== undefined && !entries[file])
      const status = current.failed.includes(file) ? 'failed' : loading ? 'loading'
        : entries[file] ? entries[file].asset.empty ? 'empty' : 'ready' : 'idle'
      states[layer.name] = { status, colour: asset?.colour }
    }
    return {
      states,
      assets,
      board: current.board,
      viewBox: Object.values(entries).find(entry => entry.asset.viewBox)?.asset.viewBox
        ?? [0, 0, project.design.width, project.design.height],
      adapted: view.layers.some(layer =>
        (view.isVisible(layer.name) || view.focus === layer.name) && assets[layer.name]?.adapted),
      retry,
    }
  }, [urls, identity, view, current, project.design.width, project.design.height, retry])
}
