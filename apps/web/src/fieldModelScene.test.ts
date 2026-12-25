import { PerspectiveCamera, Vector3 } from 'three'
import { describe, expect, it } from 'vitest'
import { boxDistance } from './fieldModelScene'

describe('boxDistance', () => {
  it.each([[50, 1.6, 18, 1.5], [40, 12, 30, 1.5], [50, 1.6, 18, 0.5]])('fits a board of %s x %s x %s mm into a canvas of %s', (x, y, z, aspect) => {
    const size = new Vector3(x, y, z)
    const towards = new Vector3(0.35, 1, 0.85).normalize()
    const vertical = Math.tan(Math.PI / 9)
    const camera = new PerspectiveCamera(40, aspect, 0.1, 1000)
    camera.position.copy(towards).multiplyScalar(boxDistance(size, towards, { horizontal: vertical * aspect, vertical }))
    camera.lookAt(0, 0, 0)
    camera.updateMatrixWorld()
    const reached = [-0.5, 0.5].flatMap(a => [-0.5, 0.5].flatMap(b => [-0.5, 0.5].map(c => {
      const corner = new Vector3(a * x, b * y, c * z).project(camera)
      return Math.max(Math.abs(corner.x), Math.abs(corner.y))
    })))
    expect(Math.max(...reached)).toBeCloseTo(1, 6)
  })
})
