import { describe, expect, it } from 'vitest'
import { parseBoard, touchesLayer } from './boardGeometry'

function board(contents: string) {
  const result = parseBoard(`(kicad_pcb ${contents})`)
  if (!result.ok) throw new Error(result.error)
  return result.board
}

describe('board geometry', () => {
  it('resolves named and numbered nets on tracks, arcs and vias', () => {
    const result = board(`(net 3 "3V3")
      (segment (start 0 0) (end 1 2) (width 0.2) (layer "F.Cu") (net "named"))
      (arc (start 0 0) (mid 1 1) (end 2 0) (width 0.3) (layer "B.Cu") (net 3))
      (via (at 1 2) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 3 "3V3"))`)
    expect(result.tracks.map(track => track.net)).toEqual(['named', '3V3'])
    expect(result.tracks[1].d).toContain(' A 1 1 ')
    expect(result.vias[0]).toEqual({ net: '3V3', layers: ['F.Cu', 'B.Cu'], x: 1, y: 2, size: 0.8, drill: 0.4 })
  })

  it('transforms local pad positions while retaining absolute pad orientation on both sides', () => {
    const result = board(`
      (footprint "a" (layer "F.Cu") (at 10 20 90) (property "Reference" "U1")
        (pad "1" smd rect (at 2 1 90) (size 2 1) (layers "F.Cu") (net "N")))
      (footprint "b" (layer "B.Cu") (at 0 0 45) (property "Reference" "U2")
        (pad "2" smd rect (at 1 0 45) (size 2 1) (layers "B.Cu")))`)
    expect(result.pads[0].x).toBeCloseTo(11)
    expect(result.pads[0].y).toBeCloseTo(18)
    expect(result.pads[0].d).toContain('10.5 19')
    expect(result.pads[1].x).toBeCloseTo(Math.SQRT1_2)
    expect(result.pads[1].y).toBeCloseTo(-Math.SQRT1_2)
  })

  it('creates all pad shapes and includes custom polygons and courtyard bounds', () => {
    const pads = ['rect', 'roundrect', 'circle', 'oval', 'trapezoid', 'custom'].map((shape, index) =>
      `(pad "${index}" smd ${shape} (at ${index * 3} 0) (size 2 1) (layers "*.Cu") (roundrect_rratio 0.25)
       ${shape === 'custom' ? '(primitives (gr_poly (pts (xy 0 0) (xy 3 0) (xy 0 2))))' : ''})`).join('')
    const result = board(`(footprint "f" (layer "F.Cu") (at 0 0) (property "Reference" "J1") ${pads}
      (fp_rect (start -5 -4) (end 5 4) (layer "F.CrtYd")))`)
    expect(result.pads).toHaveLength(6)
    expect(result.pads[0].d).not.toContain(' A ')
    for (const index of [1, 2, 3]) expect(result.pads[index].d).toContain(' A ')
    expect(result.pads[4].d).not.toContain(' A ')
    expect(result.pads[5].d.match(/M /g)).toHaveLength(2)
    expect(result.parts[0].x).toBe(-5)
    expect(result.parts[0].width).toBe(23)
  })

  it('handles layer wildcards', () => {
    expect(touchesLayer(['*.Cu'], 'In3.Cu')).toBe(true)
    expect(touchesLayer(['F&B.Cu'], 'F.Cu')).toBe(true)
    expect(touchesLayer(['F&B.Cu'], 'B.Cu')).toBe(true)
    expect(touchesLayer(['F&B.Cu'], 'In1.Cu')).toBe(false)
    expect(touchesLayer(['*.Cu'], 'F.Mask')).toBe(false)
  })

  it('uses filled polygon layers and ignores keepouts and outlines', () => {
    const result = board(`(zone (net "N") (layer "F.Cu") (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1)))
      (filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))
      (zone (net "N") (keepout (tracks not_allowed)) (filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))`)
    expect(result.zones).toEqual([{ net: 'N', layer: 'B.Cu', d: 'M 0 0 L 1 0 L 1 1 Z' }])
  })

  it('decodes quoted escapes and rejects malformed, deep and oversized input', () => {
    expect(board('(segment (start 0 0) (end 1 1) (width 1) (layer "F.Cu") (net "a\\"b\\\\c"))').tracks[0].net).toBe('a"b\\c')
    expect(parseBoard('(kicad_pcb "bad)')).toMatchObject({ ok: false })
    expect(parseBoard(`(kicad_pcb ${'('.repeat(101)}${')'.repeat(101)})`)).toMatchObject({ ok: false })
    expect(parseBoard(`(kicad_pcb ${' '.repeat(20 * 1024 * 1024)})`)).toMatchObject({ ok: false })
    expect(board('(segment (start NaN 0) (end 1 1) (width 1))').tracks).toHaveLength(0)
  })
})
