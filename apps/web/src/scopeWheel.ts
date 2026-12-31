export type Swipe = 'pan' | 'page'

export function wheelPan(event: Pick<WheelEvent, 'deltaX' | 'deltaY' | 'deltaMode' | 'shiftKey'>, swipe: Swipe | null): { swipe: Swipe | null; pixels: number } {
  const sideways = event.deltaX || (event.shiftKey ? event.deltaY : 0)
  const vertical = event.shiftKey && !event.deltaX ? 0 : event.deltaY
  const factor = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 800 : 1
  return { swipe: swipe ?? (sideways || vertical ? Math.abs(sideways) > Math.abs(vertical) ? 'pan' : 'page' : null), pixels: sideways * factor }
}
