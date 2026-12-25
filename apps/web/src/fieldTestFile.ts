/** Writes small field data files for tests, by the contract and not with the reader's code. */
export type TestBlock = { offset: number; type: string; shape: number[]; scale?: number | number[] }

const WRITERS = {
  f4: { size: 4, write: (view: DataView, at: number, value: number) => view.setFloat32(at, value, true) },
  i2: { size: 2, write: (view: DataView, at: number, value: number) => view.setInt16(at, value, true) },
  u2: { size: 2, write: (view: DataView, at: number, value: number) => view.setUint16(at, value, true) },
  u4: { size: 4, write: (view: DataView, at: number, value: number) => view.setUint32(at, value, true) },
  u1: { size: 1, write: (view: DataView, at: number, value: number) => view.setUint8(at, value) },
}

export class TestFile {
  private readonly blocks: Uint8Array[] = []
  private length = 0

  add(type: keyof typeof WRITERS, shape: number[], values: number[], scale?: number | number[]): TestBlock {
    if (values.length !== shape.reduce((product, length) => product * length, 1)) throw new Error('values do not fill the shape')
    const { size, write } = WRITERS[type]
    const bytes = new Uint8Array(values.length * size)
    values.forEach((value, index) => write(new DataView(bytes.buffer), index * size, value))
    const offset = this.length
    this.blocks.push(bytes)
    this.length += bytes.length
    return { offset, type, shape, ...(scale === undefined ? {} : { scale }) }
  }

  pack(header: object, version = 1): ArrayBuffer {
    const text = new TextEncoder().encode(JSON.stringify(header))
    const headerLength = Math.ceil(text.length / 4) * 4
    const file = new Uint8Array(12 + headerLength + this.length).fill(0x20)
    file.set(new TextEncoder().encode('TRCF'))
    new DataView(file.buffer).setUint32(4, version, true)
    new DataView(file.buffer).setUint32(8, headerLength, true)
    file.set(text, 12)
    let at = 12 + headerLength
    for (const block of this.blocks) {
      file.set(block, at)
      at += block.length
    }
    return file.buffer
  }
}

/** The parts of a header that a test does not care about. */
export const plainHeader = {
  version: 1, result: 'r1', revision: 'v1', board_sha256: 'b1', analysis: 'tran',
  stack: { assumed: true },
  layers: [
    { name: 'F.Cu', depth_mm: 0, thickness_mm: 0.035, model_z_mm: 1.545 },
    { name: 'In1.Cu', depth_mm: 0.235, thickness_mm: 0.0175, model_z_mm: 1.03 },
    { name: 'B.Cu', depth_mm: 1.565, thickness_mm: 0.035, model_z_mm: 0 },
  ],
  limits: { highest_hz: 1.7e8, reproduction_error_pct: 1, mesh: {}, notes: [] },
  bases: {}, copper: [],
}
