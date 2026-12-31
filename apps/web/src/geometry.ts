/** Pointer travel in CSS pixels beyond which a press counts as a drag rather than a click. */
export const DRAG_THRESHOLD_PX = 4

export interface PositionedComponent {
  ref: string
  x: number
  y: number
  pins: Record<string, string>
}

export function parseViewBox(value: string): [number, number, number, number] | undefined {
  const numbers = value.trim().split(/[\s,]+/).map(Number)
  if (numbers.length !== 4 || !numbers.every(Number.isFinite) || numbers[2] <= 0 || numbers[3] <= 0) return undefined
  return numbers as [number, number, number, number]
}

export interface Viewport { zoom: number; x: number; y: number }
export interface Insets { top: number; right: number; bottom: number; left: number }

export function zoomAt(view: Viewport, factor: number, point: { x: number; y: number }, limits: { min: number; max: number }): Viewport {
  const zoom = Math.min(limits.max, Math.max(limits.min, view.zoom * factor))
  const ratio = zoom / view.zoom
  return { zoom, x: point.x - (point.x - view.x) * ratio, y: point.y - (point.y - view.y) * ratio }
}

export function fitToRegion(canvas: { width: number; height: number }, aspect: number, insets: Insets): Viewport {
  const { width, height } = canvas
  const regionWidth = width - insets.left - insets.right
  const regionHeight = height - insets.top - insets.bottom
  if (![width, height, aspect, regionWidth, regionHeight].every(value => Number.isFinite(value) && value > 0)) {
    return { zoom: 1, x: 0, y: 0 }
  }
  const baseWidth = Math.min(width, height * aspect)
  const baseHeight = baseWidth / aspect
  const zoom = Math.min(regionWidth / baseWidth, regionHeight / baseHeight)
  return { zoom, x: (insets.left - insets.right) / 2, y: (insets.top - insets.bottom) / 2 }
}

export function linkedNets<T extends PositionedComponent>(components: T[]) {
  const nets = new Map<string, T[]>()
  for (const component of components) {
    for (const net of new Set(Object.values(component.pins))) {
      if (net) nets.set(net, [...(nets.get(net) ?? []), component])
    }
  }
  return [...nets].flatMap(([net, members]) =>
    members.slice(1).map(to => ({ net, from: members[0], to })),
  )
}
