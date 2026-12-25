export type LayerGroupId = 'board' | 'top' | 'inner' | 'bottom' | 'documentation'
export interface LayoutLayer { name: string; file: string; noFillFile?: string; group: LayerGroupId }
export interface LayerGroup { id: LayerGroupId; label: string; layers: LayoutLayer[] }
export type LayoutPreset = 'all' | 'copper' | 'top' | 'bottom'
export type LayerStatus = 'idle' | 'loading' | 'ready' | 'empty' | 'failed'
export interface LayerState { status: LayerStatus; colour?: string }
export interface SavedLayoutView { visibility: Record<string, boolean>; fills: Record<string, boolean>; flipped: boolean; labels: boolean; field?: SavedFieldDisplay }
/** How Layout and 3D View show Lab results. Opacities are 0 to 1. */
export interface SavedFieldDisplay { shownInLayout: boolean; shownIn3D: boolean; kicadOpacity: number; modelOpacity: number; board: boolean; components: boolean }
export const defaultFieldDisplay: SavedFieldDisplay = { shownInLayout: false, shownIn3D: false, kicadOpacity: 0.35, modelOpacity: 0.85, board: true, components: true }

const groupNames: Record<LayerGroupId, string> = {
  board: 'Board', top: 'Top', inner: 'Inner copper', bottom: 'Bottom', documentation: 'Documentation',
}
const fixedLayers: [string, LayerGroupId][] = [
  ['Edge.Cuts', 'board'],
  ['F.Silkscreen', 'top'], ['F.Paste', 'top'], ['F.Mask', 'top'], ['F.Cu', 'top'],
  ['B.Cu', 'bottom'], ['B.Mask', 'bottom'], ['B.Paste', 'bottom'], ['B.Silkscreen', 'bottom'],
  ['F.Courtyard', 'documentation'], ['F.Fab', 'documentation'], ['B.Courtyard', 'documentation'], ['B.Fab', 'documentation'],
]

export function isCopper(name: string): boolean {
  return /^(?:F|B|In[1-9]\d*)\.Cu$/.test(name)
}

export function isLegacyRender(files: string[]): boolean {
  return !files.includes('pcb-Edge_Cuts.svg')
}

export function layoutLayers(files: string[]): LayoutLayer[] {
  const available = new Set(files)
  const inner = files.flatMap(file => {
    const match = /^pcb-In([1-9]\d*)_Cu\.svg$/.exec(file)
    return match ? [Number(match[1])] : []
  })
  const names: [string, LayerGroupId][] = [
    ...fixedLayers.slice(0, 5),
    ...[...new Set(inner)].sort((a, b) => a - b).map((number): [string, LayerGroupId] => [`In${number}.Cu`, 'inner']),
    ...fixedLayers.slice(5),
  ]
  const legacy = isLegacyRender(files)
  const layers = names.flatMap(([name, group]) => {
    const base = `pcb-${name.replaceAll('.', '_')}`
    const file = `${base}.svg`
    if (!available.has(file)) return []
    const noFillFile = `${base}-nofill.svg`
    return [{ name, file, group, ...(!legacy && isCopper(name) && available.has(noFillFile) ? { noFillFile } : {}) }]
  })
  return layers.length === 0 && available.has('pcb.svg') ? [{ name: 'Top view', file: 'pcb.svg', group: 'top' }] : layers
}

export function layerGroups(layers: LayoutLayer[]): LayerGroup[] {
  return (Object.keys(groupNames) as LayerGroupId[]).flatMap(id => {
    const members = layers.filter(layer => layer.group === id)
    return members.length ? [{ id, label: groupNames[id], layers: members }] : []
  })
}

export function defaultVisible(name: string): boolean {
  return isCopper(name) || name === 'Edge.Cuts' || name === 'F.Silkscreen' || name === 'B.Silkscreen' || name === 'Top view'
}

export function presetLayers(preset: LayoutPreset, layers: LayoutLayer[]): string[] {
  return layers.filter(layer => preset === 'all' || layer.name === 'Edge.Cuts' ||
    (preset === 'copper' ? isCopper(layer.name) : layer.group === preset)).map(layer => layer.name)
}

export function stackOrder(layers: LayoutLayer[], flipped: boolean): LayoutLayer[] {
  const front = layers.filter(layer => layer.name.startsWith('F.') || layer.name === 'Top view')
  const back = layers.filter(layer => layer.name.startsWith('B.'))
  const inner = layers.filter(layer => layer.group === 'inner')
  const edge = layers.filter(layer => layer.name === 'Edge.Cuts')
  const frontPhysical = front.filter(layer => layer.group !== 'documentation')
  const frontDocumentation = front.filter(layer => layer.group === 'documentation')
  const order = [...back].reverse().concat([...inner].reverse(), frontPhysical.reverse(), frontDocumentation)
  return (flipped ? order.reverse() : order).concat(edge)
}

function booleanRecord(value: unknown): Record<string, boolean> {
  const result: Record<string, boolean> = Object.create(null)
  if (!value || typeof value !== 'object' || Array.isArray(value)) return result
  for (const [key, entry] of Object.entries(value)) {
    if (key !== '__proto__' && key !== 'constructor' && key !== 'prototype' && typeof entry === 'boolean') result[key] = entry
  }
  return result
}

function savedFieldDisplay(value: unknown): SavedFieldDisplay | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const record = value as Record<string, unknown>
  const flag = (key: 'shownInLayout' | 'shownIn3D' | 'board' | 'components') => {
    const saved = record[key]
    return typeof saved === 'boolean' ? saved : defaultFieldDisplay[key]
  }
  const opacity = (key: 'kicadOpacity' | 'modelOpacity') => {
    const saved = record[key]
    return typeof saved === 'number' && saved >= 0 && saved <= 1 ? saved : defaultFieldDisplay[key]
  }
  return {
    shownInLayout: flag('shownInLayout'), shownIn3D: flag('shownIn3D'), board: flag('board'), components: flag('components'),
    kicadOpacity: opacity('kicadOpacity'), modelOpacity: opacity('modelOpacity'),
  }
}

export function parseSavedView(raw: string | null): SavedLayoutView {
  const defaults: SavedLayoutView = { visibility: {}, fills: {}, flipped: false, labels: false }
  if (!raw) return defaults
  try {
    const value: unknown = JSON.parse(raw)
    if (!value || typeof value !== 'object' || Array.isArray(value)) return defaults
    const record = value as Record<string, unknown>
    const field = savedFieldDisplay(record.field)
    return {
      visibility: booleanRecord(record.visibility),
      fills: booleanRecord(record.fills),
      flipped: typeof record.flipped === 'boolean' ? record.flipped : false,
      labels: typeof record.labels === 'boolean' ? record.labels : false,
      ...(field ? { field } : {}),
    }
  } catch {
    return defaults
  }
}

// KiCad plots drill holes in black on every layer, so a layer drawn only in black has no content of its own.
export function isEmptyLayer(svg: string): boolean {
  const content = svg.replace(/<!--[\s\S]*?-->/g, '').replace(/<defs\b[^>]*>[\s\S]*?<\/defs\s*>/gi, '')
  return !layerColour(content) || !/<(?:path|line|polyline|polygon|circle|ellipse|rect|text|image|use)\b/i.test(content)
}

export function layerColour(svg: string): string | undefined {
  const counts = new Map<string, number>()
  for (const match of svg.matchAll(/#[0-9a-fA-F]{6}\b/g)) {
    const colour = match[0].toUpperCase()
    if (colour !== '#000000' && colour !== '#FFFFFF') counts.set(colour, (counts.get(colour) ?? 0) + 1)
  }
  return [...counts].sort((a, b) => b[1] - a[1])[0]?.[0]
}
