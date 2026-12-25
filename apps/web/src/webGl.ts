interface Graphics { hasWebGl: boolean; isSoftware: boolean }

const SOFTWARE = /swiftshader|llvmpipe|software|basic render/i
let known: Graphics | null = null

/** Asks once and gives the test context back at once. */
function graphics(): Graphics {
  if (!known) {
    const context = document.createElement('canvas').getContext('webgl2')
    const details = context?.getExtension('WEBGL_debug_renderer_info')
    const renderer = context?.getParameter(details ? details.UNMASKED_RENDERER_WEBGL : context.RENDERER)
    known = { hasWebGl: !!context, isSoftware: !context || SOFTWARE.test(String(renderer)) }
    context?.getExtension('WEBGL_lose_context')?.loseContext()
  }
  return known
}

/** Whether the browser can draw the 3D model. */
export const hasWebGl = () => graphics().hasWebGl

/** Without a graphics card, a canvas is three times faster when its pixels stay in memory; with one, three times slower. */
export const drawsInSoftware = () => graphics().isSoftware
