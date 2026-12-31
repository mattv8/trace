interface ColourTable {
  /** 256 colours, RGBA. */
  bytes: Uint8ClampedArray<ArrayBuffer>
  words: Uint32Array
}

export interface FieldColours {
  sequential: ColourTable
  /** From the middle to the far orange end, for values against the usual direction. */
  opposite: ColourTable
  diverging: ColourTable
  copper: { usual: ColourTable; opposite: ColourTable }
  sheer: { usual: ColourTable; opposite: ColourTable }
  /** The colour of idle copper where the legend has to show it, because it differs from the one in Layout. */
  idle: string | null
}

const COLOUR_STEPS = 256
const QUIET_SHARE = 0.02
const SHEER_ALPHA = 225
const SHEER_RISE = 3.2
const SEQUENTIAL = Array.from({ length: 9 }, (_, index) => `--field-seq-${index}`)
const BLUE = ['--field-div-neg-3', '--field-div-neg-2', '--field-div-neg-1']
const ORANGE = ['--field-div-mid', '--field-div-pos-1', '--field-div-pos-2', '--field-div-pos-3']

function parseColour(text: string): number[] {
  const hex = /^#([0-9a-f]{6})$/i.exec(text.trim())
  if (hex) return [0, 2, 4].map(from => parseInt(hex[1].slice(from, from + 2), 16))
  const rgb = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/.exec(text.trim())
  if (!rgb) throw new Error(`Not a colour: ${text}`)
  return rgb.slice(1, 4).map(Number)
}

function colourTable(at: (step: number) => number[]): ColourTable {
  const words = new Uint32Array(COLOUR_STEPS)
  const bytes = new Uint8ClampedArray(words.buffer)
  for (let step = 0; step < COLOUR_STEPS; step++) bytes.set(at(step), step * 4)
  return { bytes, words }
}

/** The stops lie on whole steps, so each of them appears exactly. */
function ramp(stops: number[][]): ColourTable {
  const steps = stops.map((_, index) => Math.round(index * (COLOUR_STEPS - 1) / (stops.length - 1)))
  return colourTable(step => {
    const next = Math.max(1, steps.findIndex(stop => stop >= step))
    const share = (step - steps[next - 1]) / (steps[next] - steps[next - 1])
    return [...stops[next].map((channel, index) => stops[next - 1][index] * (1 - share) + channel * share), 255]
  })
}

const colourAt = ({ bytes }: ColourTable, step: number) => [...bytes.subarray(step * 4, step * 4 + 4)]

function quieted(table: ColourTable, quiet: number[]): ColourTable {
  return colourTable(step => step < QUIET_SHARE * (COLOUR_STEPS - 1) ? [...quiet, 255] : colourAt(table, step))
}

function faded(table: ColourTable): ColourTable {
  return colourTable(step => [
    ...colourAt(table, step).slice(0, 3), Math.min(1, step / (COLOUR_STEPS - 1) * SHEER_RISE) * SHEER_ALPHA,
  ])
}

/** What the copper lies on: the canvas of Layout, or KiCad's model, which is dark in both appearances. */
export type FieldGround = 'canvas' | 'model'

export function fieldColours(resolve: (token: string) => string, ground: FieldGround = 'canvas'): FieldColours {
  const read = (tokens: string[]) => tokens.map(token => parseColour(resolve(token)))
  const sequential = ramp(read(SEQUENTIAL))
  const opposite = ramp(read(ORANGE))
  const diverging = ramp(read([...BLUE, ...ORANGE]))
  const [onCanvas, onModel] = read(['--field-quiet', '--field-quiet-model'])
  const quiet = ground === 'model' ? onModel : onCanvas
  return {
    sequential, opposite, diverging,
    copper: { usual: quieted(sequential, quiet), opposite: quieted(opposite, quiet) },
    sheer: { usual: faded(sequential), opposite: faded(opposite) },
    idle: quiet.join() === onCanvas.join() ? null : `rgb(${quiet.join(', ')})`,
  }
}

/** The colours in the appearance of an element. Read them again when the appearance changes. */
export function readFieldColours(element: HTMLElement, ground: FieldGround = 'canvas'): FieldColours {
  const probe = document.createElement('span')
  probe.style.display = 'none'
  element.appendChild(probe)
  try {
    return fieldColours(token => {
      probe.style.color = `var(${token})`
      return getComputedStyle(probe).color
    }, ground)
  } finally {
    probe.remove()
  }
}
