import { useEffect, useMemo, useState } from 'react'
import {
  defaultFieldDisplay, defaultVisible, isLegacyRender, layerGroups, layoutLayers, parseSavedView, presetLayers,
  type LayerGroup, type LayoutLayer, type LayoutPreset, type SavedFieldDisplay, type SavedLayoutView,
} from './layoutView'

export interface Point { x: number; y: number }
export interface LayoutView {
  layers: LayoutLayer[]; groups: LayerGroup[]; legacy: boolean
  isVisible(name: string): boolean; setVisible(names: string[], visible: boolean): void
  preset: LayoutPreset | null; applyPreset(preset: LayoutPreset): void
  fillShown(name: string): boolean; setFills(names: string[], shown: boolean): void; fillLayers: string[]
  /** What the person set for a plane's fill, undefined while nothing was set. */
  fillChoice?(name: string): boolean | undefined
  focus: string | null; toggleFocus(name: string): void; stepFocus(offset: 1 | -1): void; clearFocus(): void
  canFlip: boolean; flipped: boolean; setFlipped(flipped: boolean): void
  labels: boolean; setLabels(labels: boolean): void
  measuring: boolean; points: Point[]; startMeasure(): void; addPoint(point: Point): void; stopMeasure(): void
  reset(): void
}
/** The view of the open project, with the field display that is saved beside it. */
export interface ProjectLayoutView extends LayoutView {
  fieldDisplay: SavedFieldDisplay
  setFieldDisplay(change: Partial<SavedFieldDisplay>): void
}

interface ViewState {
  project: string
  saved: SavedLayoutView
  focus: string | null
  measuring: boolean
  points: Point[]
}

function loadState(project: string): ViewState {
  let raw: string | null = null
  try { raw = localStorage.getItem(`trace-layout-view:${project}`) } catch { /* Storage is optional. */ }
  return { project, saved: parseSavedView(raw), focus: null, measuring: false, points: [] }
}

export function useLayoutView(projectName: string, files: string[]): ProjectLayoutView {
  const fileKey = JSON.stringify([...files].sort())
  const data = useMemo(() => {
    const names: string[] = JSON.parse(fileKey)
    const layers = layoutLayers(names)
    return { layers, groups: layerGroups(layers), legacy: isLegacyRender(names), fillLayers: layers.filter(layer => layer.noFillFile).map(layer => layer.name) }
  }, [fileKey])
  const [state, setState] = useState(() => loadState(projectName))
  if (state.project !== projectName) setState(loadState(projectName))
  else if (state.focus && !data.layers.some(layer => layer.name === state.focus)) setState({ ...state, focus: null })
  // Without renders nothing on the page could end it, and it should not come back by itself with the next ones.
  else if (state.measuring && !data.layers.length) setState({ ...state, measuring: false, points: [] })

  useEffect(() => {
    if (!state.project) return
    try { localStorage.setItem(`trace-layout-view:${state.project}`, JSON.stringify(state.saved)) } catch { /* Storage is optional. */ }
  }, [state.project, state.saved])

  return useMemo(() => {
    const isVisible = (name: string) => state.saved.visibility[name] ?? defaultVisible(name)
    const canFlip = data.layers.some(layer => layer.name.startsWith('B.'))
    const presets: LayoutPreset[] = ['all', 'copper', 'top', 'bottom']
    const preset = presets.find(candidate => {
      const names = new Set(presetLayers(candidate, data.layers))
      return data.layers.every(layer => isVisible(layer.name) === names.has(layer.name))
    }) ?? null
    return {
      ...data, isVisible, preset,
      setVisible: (names, visible) => setState(previous => ({
        ...previous, saved: { ...previous.saved, visibility: { ...previous.saved.visibility, ...Object.fromEntries(names.map(name => [name, visible])) } },
      })),
      applyPreset: selected => setState(previous => {
        const names = new Set(presetLayers(selected, data.layers))
        return { ...previous, focus: null, saved: { ...previous.saved, visibility: Object.fromEntries(data.layers.map(layer => [layer.name, names.has(layer.name)])) } }
      }),
      fillShown: name => state.saved.fills[name] ?? false,
      fillChoice: name => state.saved.fills[name],
      setFills: (names, shown) => setState(previous => ({
        ...previous, saved: { ...previous.saved, fills: { ...previous.saved.fills, ...Object.fromEntries(names.map(name => [name, shown])) } },
      })),
      focus: state.focus,
      toggleFocus: name => setState(previous => ({ ...previous, focus: previous.focus === name ? null : name })),
      stepFocus: offset => setState(previous => {
        const visible = data.layers.filter(layer => previous.saved.visibility[layer.name] ?? defaultVisible(layer.name))
        if (!visible.length) return { ...previous, focus: null }
        const index = visible.findIndex(layer => layer.name === previous.focus)
        const next = index < 0 ? (offset === 1 ? 0 : visible.length - 1) : (index + offset + visible.length) % visible.length
        return { ...previous, focus: visible[next].name }
      }),
      clearFocus: () => setState(previous => ({ ...previous, focus: null })),
      canFlip, flipped: canFlip && state.saved.flipped,
      setFlipped: flipped => setState(previous => ({ ...previous, saved: { ...previous.saved, flipped } })),
      labels: state.saved.labels,
      setLabels: labels => setState(previous => ({ ...previous, saved: { ...previous.saved, labels } })),
      measuring: state.measuring, points: state.points,
      startMeasure: () => setState(previous => ({ ...previous, measuring: true, points: [] })),
      addPoint: point => setState(previous => ({ ...previous, points: previous.points.length >= 2 ? [point] : [...previous.points, point] })),
      stopMeasure: () => setState(previous => ({ ...previous, measuring: false, points: [] })),
      reset: () => setState(previous => ({ ...previous, saved: { ...parseSavedView(null), field: previous.saved.field }, focus: null, measuring: false, points: [] })),
      fieldDisplay: state.saved.field ?? defaultFieldDisplay,
      setFieldDisplay: change => setState(previous => ({ ...previous, saved: { ...previous.saved, field: { ...defaultFieldDisplay, ...previous.saved.field, ...change } } })),
    } satisfies ProjectLayoutView
  }, [data, state])
}

/** With a result on them, planes are filled unless the person has hidden their fill. */
export function withPlanes(view: LayoutView): LayoutView {
  return { ...view, fillShown: name => view.fillChoice?.(name) ?? view.fillLayers.includes(name) }
}
