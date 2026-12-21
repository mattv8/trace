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

export function fitView(width: number, height: number, viewportWidth: number, viewportHeight: number) {
  if (width <= 0 || height <= 0 || viewportWidth <= 0 || viewportHeight <= 0) {
    return { scale: 1, x: 0, y: 0 }
  }
  const scale = Math.min(viewportWidth / width, viewportHeight / height) * 0.88
  return { scale, x: (viewportWidth - width * scale) / 2, y: (viewportHeight - height * scale) / 2 }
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
