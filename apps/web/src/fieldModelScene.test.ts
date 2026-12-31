import { BoxGeometry, Group, Mesh, MeshBasicMaterial, PerspectiveCamera, Vector3 } from 'three'
import type { GLTF } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BoardHint } from './boardHint'
import { BoardMarks, type MarksHintContext } from './fieldModelMarks'
import { BoardScene, boxDistance } from './fieldModelScene'
import type * as FlowMarks from './flowMarks'

const frame = vi.hoisted(() => ({ draw: (_now: number): unknown => undefined, wake: vi.fn() }))

vi.mock('three', async importOriginal => ({
  ...await importOriginal<object>(),
  WebGLRenderer: class {
    domElement = { style: {}, addEventListener: () => {}, remove: () => {} }
    setPixelRatio() {}
    getPixelRatio() { return 1 }
    setSize() {}
    render() {}
  },
}))
vi.mock('./flowMarks', async importOriginal => ({
  ...await importOriginal<typeof FlowMarks>(),
  framesInView: (_host: unknown, draw: typeof frame.draw) => { frame.draw = draw; return { wake: frame.wake, stop: () => {} } },
}))
vi.mock('three/examples/jsm/controls/OrbitControls.js', async () => {
  const three = await import('three')
  return {
    OrbitControls: class {
      target = new three.Vector3()
      minDistance = 0
      maxDistance = Infinity
      constructor(private readonly camera: PerspectiveCamera) {}
      update() { this.camera.lookAt(this.target) }
      addEventListener() {}
    },
  }
})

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

describe('hints over the model alone', () => {
  const hint: BoardHint = { kind: 'result', resultId: 'run-1', scope: [], diffs: [], connections: [], place: null, declared: [{ id: 'part:U1', kind: 'part', name: 'U1' }] }
  const context: MarksHintContext = {
    pads: [], tracks: [], parts: [{ ref: 'U1', x: -1, y: -1, width: 2, height: 2 }], layers: [{ name: 'F.Cu', depth_mm: 0, thickness_mm: 0.035, model_z_mm: 1.5 }],
  }
  const element = () => ({ style: {}, dataset: {}, append: () => {}, replaceChildren: () => {}, setAttribute: () => {} })

  beforeEach(() => {
    vi.stubGlobal('document', { createElement: element, createElementNS: element })
    vi.stubGlobal('window', { devicePixelRatio: 1, matchMedia: () => ({ matches: true, addEventListener: () => {} }) })
    vi.stubGlobal('ResizeObserver', class { observe() {} })
  })
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

  function sceneOfModel() {
    const model = new Group()
    model.add(new Mesh(new BoxGeometry(0.05, 0.0016, 0.03), new MeshBasicMaterial()))
    const host = { clientWidth: 600, clientHeight: 400, append: () => {} } as unknown as HTMLElement
    const scene = new BoardScene(host, { scene: model } as unknown as GLTF, { onPart: () => {}, onNet: () => {}, onPad: () => {} }, 'top')
    scene.show(null)
    frame.draw(0)
    return { scene, place: vi.spyOn(BoardMarks.prototype, 'place'), show: vi.spyOn(scene, 'show'), showMarks: vi.spyOn(BoardMarks.prototype, 'show') }
  }

  it('places a hint once there is a context, without showing the scene again', () => {
    const { scene, place, show, showMarks } = sceneOfModel()
    scene.setHint(hint)
    expect(place).not.toHaveBeenCalled()
    scene.setHintContext(context)
    expect(place).toHaveBeenCalledTimes(1)
    scene.setHint({ ...hint })
    scene.setHint(null)
    expect(place).toHaveBeenCalledTimes(3)
    scene.setHintContext(null)
    expect(place).toHaveBeenCalledTimes(3)
    expect(show).not.toHaveBeenCalled()
    expect(showMarks).not.toHaveBeenCalled()
  })

  it('follows the camera and its side only while there is a hint', () => {
    const { scene, place } = sceneOfModel()
    scene.setHintContext(context)
    scene.zoom(2)
    frame.draw(100)
    expect(place).not.toHaveBeenCalled()
    scene.setHint(hint)
    place.mockClear()
    frame.draw(200)
    expect(place).not.toHaveBeenCalled()
    scene.zoom(2)
    frame.draw(300)
    expect(place.mock.lastCall?.[0].side).toBe('top')
    scene.look('bottom')
    frame.draw(400)
    expect(place).toHaveBeenCalledTimes(2)
    expect(place.mock.lastCall?.[0].side).toBe('bottom')
  })

  it('changes original model node visibility without merging or replacing materials', () => {
    const original = new Group()
    const board = new Mesh(new BoxGeometry(0.05, 0.0016, 0.03), new MeshBasicMaterial())
    const component = new Mesh(new BoxGeometry(0.01, 0.01, 0.01), new MeshBasicMaterial())
    board.name = 'board_PCB'
    component.name = 'U1'
    original.add(board, component)
    const materials = [board.material, component.material]
    const host = { clientWidth: 600, clientHeight: 400, append: () => {} } as unknown as HTMLElement
    const scene = new BoardScene(host, { scene: original } as unknown as GLTF, { onPart: () => {}, onNet: () => {}, onPad: () => {} }, 'top')
    scene.show(null)
    frame.draw(0)
    const parent = original.parent!
    const children = [...parent.children]

    scene.setModelVisibility({ board: true, components: false })
    frame.draw(1)
    expect([original.visible, board.visible, component.visible]).toEqual([true, true, false])
    expect(parent.children).toEqual(children)
    expect([board.material, component.material]).toEqual(materials)
    expect(board.material).toBe(materials[0])
    expect(component.material).toBe(materials[1])
    expect(materials.every(material => !material.transparent && material.opacity === 1)).toBe(true)

    scene.setModelVisibility({ board: false, components: false })
    frame.draw(2)
    expect([original.visible, board.visible, component.visible]).toEqual([false, false, false])
    scene.setModelVisibility({ board: false, components: true })
    frame.draw(3)
    expect([original.visible, board.visible, component.visible]).toEqual([true, false, true])
    scene.setModelVisibility({ board: true, components: true })
    frame.draw(4)
    expect([original.visible, board.visible, component.visible]).toEqual([true, true, true])

    scene.setModelVisibility({ board: true, components: false })
    scene.show(null)
    frame.draw(5)
    frame.wake.mockClear()
    scene.setModelVisibility({ board: true, components: true })
    expect(frame.wake).toHaveBeenCalledTimes(1)
    scene.setModelVisibility({ board: true, components: true })
    expect(frame.wake).toHaveBeenCalledTimes(1)
    frame.draw(6)
    expect(component.visible).toBe(true)
  })
})
