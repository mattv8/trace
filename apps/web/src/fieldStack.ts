import type { FieldStackOption } from './fieldApi'

/** Own values as typed: copper in µm, gaps between copper layers in mm. */
export interface StackDraft { copper: string[]; gaps: string[]; permittivity: string[] }

const BOARD_MM = 1.6
const OUTER_COPPER_MM = 0.035
const INNER_COPPER_MM = 0.0175
const PREPREG_MM = 0.2
const PERMITTIVITY = 4.4
const UM_PER_MM = 1000
const COPPER_UM = { least: 1, most: 2000 }
const MOST_GAP_MM = 50

const exact = (value: number) => Number(value.toFixed(6))

export const layerNames = ({ layers }: Pick<FieldStackOption, 'layers'>): string[] =>
  Object.keys(layers).sort((a, b) => layers[a][0] - layers[b][0])

function stacked(names: string[], copper: number[], gaps: number[]): FieldStackOption['layers'] {
  let depth = 0
  return Object.fromEntries(names.map((name, index) => {
    const layer: [number, number] = [exact(depth), copper[index]]
    depth += copper[index] + (gaps[index] ?? 0)
    return [name, layer]
  }))
}

/** The usual 1.6 mm board with two or four copper layers, as the calculation assumes it. */
export function typicalStack(names: string[]): FieldStackOption | null {
  if (names.length !== 2 && names.length !== 4) return null
  const copper = names.map((_, index) => index === 0 || index === names.length - 1 ? OUTER_COPPER_MM : INNER_COPPER_MM)
  const dielectric = BOARD_MM - copper.reduce((sum, thickness) => sum + thickness, 0)
  const gaps = names.length === 4 ? [PREPREG_MM, dielectric - 2 * PREPREG_MM, PREPREG_MM] : [dielectric]
  return {
    layers: stacked(names, copper, gaps), resistivity_ohm_m: 1.72e-8, temperature_c: 20, via_plating_mm: 0.025, relative_uncertainty: 0.25,
    permittivity: gaps.map(() => PERMITTIVITY),
  }
}

/** Dielectric thickness between neighbouring copper layers, from the top down. */
export function stackGaps(stack: FieldStackOption): number[] {
  const faces = layerNames(stack).map(name => stack.layers[name])
  return faces.slice(1).map(([depth], index) => exact(depth - faces[index][0] - faces[index][1]))
}

export function stackToDraft(stack: FieldStackOption): StackDraft {
  const gaps = stackGaps(stack)
  return {
    copper: layerNames(stack).map(name => String(exact(stack.layers[name][1] * UM_PER_MM))),
    gaps: gaps.map(String),
    permittivity: gaps.map((_, index) => String(stack.permittivity?.[index] ?? PERMITTIVITY)),
  }
}

const parsed = (text: string) => text.trim() ? Number(text.trim().replace(',', '.')) : NaN

/** What does not appear in the form, such as plating and solder mask, stays as in `base`. */
export function stackFromDraft(draft: StackDraft, base: FieldStackOption & { assumed?: boolean }): { stack: FieldStackOption | null; problem: string | null } {
  const names = layerNames(base)
  const [copper, gaps, permittivity] = [draft.copper.map(parsed), draft.gaps.map(parsed), draft.permittivity.map(parsed)]
  const refused = (problem: string) => ({ stack: null, problem })
  const between = (index: number) => `Between ${names[index]} and ${names[index + 1]}`

  const wrongCopper = copper.findIndex(value => !(value >= COPPER_UM.least && value <= COPPER_UM.most))
  if (wrongCopper >= 0) return refused(`${names[wrongCopper]}: copper must be ${COPPER_UM.least} to ${COPPER_UM.most} µm.`)
  const wrongGap = gaps.findIndex(value => !(value > 0 && value <= MOST_GAP_MM))
  if (wrongGap >= 0) return refused(`${between(wrongGap)}: thickness must be above 0 and at most ${MOST_GAP_MM} mm.`)
  const wrongMaterial = permittivity.findIndex(value => !(value >= 1 && Number.isFinite(value)))
  if (wrongMaterial >= 0) return refused(`${between(wrongMaterial)}: permittivity must be at least 1.`)

  const { assumed: _, ...kept } = base
  return { stack: { ...kept, layers: stacked(names, copper.map(value => exact(value / UM_PER_MM)), gaps), permittivity }, problem: null }
}
