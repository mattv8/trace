const LIGHT_GROUND_COLOURS = new Map([
  ['f2eda1', '#6B6300'],
  ['e8b2a7', '#8A4B3C'],
  ['d0d2cd', '#4A4C47'],
])

const STYLE_ATTRIBUTE = /(\sstyle=")([^"]*)(")/gi
const COLOUR_DECLARATION = /(^|[^\w-])(fill|stroke):(\s*)#([0-9a-f]{6})(?![0-9a-f])/gi

function adaptDeclarations(style: string): string {
  return style.replace(COLOUR_DECLARATION, (declaration, prefix: string, property: string, space: string, hex: string) => {
    const replacement = LIGHT_GROUND_COLOURS.get(hex.toLowerCase())
    return replacement ? `${prefix}${property}:${space}${replacement}` : declaration
  })
}

export function adaptSvgForLightGround(svg: string): string {
  return svg.replace(STYLE_ATTRIBUTE, (_attribute, open: string, style: string, close: string) => `${open}${adaptDeclarations(style)}${close}`)
}
