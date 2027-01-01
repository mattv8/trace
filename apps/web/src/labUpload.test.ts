import { describe, expect, it } from 'vitest'
import { checkFile, checkSet, formatBytes, guessRole, probeFile, type UploadProbe, type UploadRole } from './labUpload'

const flashBytes = 4_194_304
const probe = (name: string, size: number, at0: number[] = [], at1000: number[] = [], at8000: number[] = []): UploadProbe =>
  ({ name, size, at0, at1000, at8000 })
const boot = probe('bootloader.bin', 18_720, [0xe9])
const partitions = probe('partitions.bin', 3072, [0xaa, 0x50])
const firmware = probe('firmware.bin', 1_153_434, [0xe9])
const flash = probe('flash.bin', flashBytes, [], [0xe9], [0xaa, 0x50])
const entry = (file: UploadProbe, role: UploadRole | null) => ({ probe: file, role })
const classicTarget = { target: 'esp32-wroom-32e-n4', flashBytes }
const c6Target = { target: 'esp32-c6-mini-1-n4', flashBytes }
const header = (chipId: number) => {
  const bytes = new Uint8Array(24)
  bytes.set([0xe9, 3])
  new DataView(bytes.buffer).setUint16(12, chipId, true)
  return Array.from(bytes)
}
const c6Boot = probe('bootloader.bin', 22_480, header(13))
const c6App = probe('firmware.bin', 161_584, header(13))
const c6Flash = probe('flash.bin', flashBytes, header(13), [0xff], [0xaa, 0x50])
const classicFlash = probe('flash.bin', flashBytes, [0xff], header(0), [0xaa, 0x50])

describe('board-specific firmware uploads', () => {
  it.each([
    [c6Flash, 'flash'], [c6Boot, 'bootloader'], [partitions, 'partitions'], [c6App, 'firmware'],
    [probe('bootloader.bin', 0x8000, header(13)), 'bootloader'],
  ] as const)('recognizes and accepts C6 %j as %s', (file, role) => {
    expect(guessRole(file, c6Target)).toBe(role)
    expect(checkFile(file, role, c6Target)).toBe('')
  })

  it.each([
    [classicFlash, 'flash', c6Target, 'ESP32-C6'],
    [probe('bootloader.bin', 18_720, header(0)), 'bootloader', c6Target, 'ESP32-C6'],
    [probe('firmware.bin', 161_584, header(0)), 'firmware', c6Target, 'ESP32-C6'],
    [c6Flash, 'flash', classicTarget, 'ESP32'],
    [c6Boot, 'bootloader', classicTarget, 'ESP32'],
    [c6App, 'firmware', classicTarget, 'ESP32'],
    [probe('firmware.bin', 161_584, header(0x010d)), 'firmware', c6Target, 'ESP32-C6'],
  ] as const)('reports a wrong-family row for %j as %s', (file, role, target, family) => {
    expect(checkFile(file, role, target)).toContain(`built for ${family}.`)
  })

  it.each([
    [probe('flash.bin', flashBytes, header(13), [], [0xff, 0xff]), 'flash'],
    [probe('bootloader.bin', 0x8001, header(13)), 'bootloader'],
    [probe('firmware.bin', 13, header(13).slice(0, 13)), 'firmware'],
    [probe('firmware.bin', 24, [0xe9, 0, ...header(13).slice(2)]), 'firmware'],
    [probe('firmware.bin', 24, [...header(13).slice(0, 23), 2]), 'firmware'],
  ] as const)('reports malformed C6 %j as %s', (file, role) => {
    expect(checkFile(file, role, c6Target)).toContain('does not look like an ESP32-C6')
  })

  it('keeps the target’s exact flash size requirement', () => {
    expect(checkFile({ ...c6Flash, size: flashBytes - 1 }, 'flash', c6Target)).toContain('exactly 4 MiB')
  })
})

describe('firmware upload', () => {
  it.each([[3072, '3072 B'], [18_720, '18.3 KiB'], [3_355_443, '3.2 MiB'], [flashBytes, '4 MiB']])('formats %i bytes', (bytes, result) => {
    expect(formatBytes(bytes)).toBe(result)
  })

  it.each([
    [flash, 'flash'], [boot, 'bootloader'], [partitions, 'partitions'], [firmware, 'firmware'],
    [probe('app.bin', 8, [0]), 'firmware'], [probe('BOOTLOADER.bin', 8), 'bootloader'],
    [probe('PARTITION.bin', 8), 'partitions'], [probe('unknown.bin', 8), null],
    [probe('x', 28671, [0xe9]), 'bootloader'], [probe('x', 28672, [0xe9]), 'firmware'],
  ] as const)('guesses %s', (file, role) => expect(guessRole(file, classicTarget)).toBe(role))

  it.each([
    [flash, 'flash', ''],
    [probe('flash.bin', flashBytes, [], [0xff], [0xff, 0xff]), 'flash', 'flash.bin does not look like an ESP32 flash image.'],
    [probe('firmware.bin', 3_355_443), 'flash', 'firmware.bin is 3.2 MiB. A full flash image for this module must be exactly 4 MiB.'],
    [boot, 'bootloader', ''], [partitions, 'partitions', ''], [firmware, 'firmware', ''],
    [probe('bad.bin', 1), 'bootloader', 'bad.bin does not look like an ESP32 boot loader.'],
    [probe('bad.bin', 28672, [0xe9]), 'bootloader', 'bad.bin does not look like an ESP32 boot loader.'],
    [probe('bad.bin', 1), 'partitions', 'bad.bin does not look like an ESP32 partition table.'],
    [probe('bad.bin', 3073, [0xaa, 0x50]), 'partitions', 'bad.bin does not look like an ESP32 partition table.'],
    [probe('app.bin', 1, [0]), 'firmware', 'app.bin does not look like an ESP32 application.'],
    [probe('app.bin', flashBytes - 0x10000, [0xe9]), 'firmware', "app.bin is too large for this module's flash."],
  ] as [UploadProbe, UploadRole, string][])('validates %s as %s', (file, role, result) => {
    expect(checkFile(file, role, classicTarget)).toBe(result)
  })

  it.each([
    [[], 'Choose the firmware files.'],
    [[entry(firmware, null)], "Can't tell what firmware.bin is. Choose its type."],
    [[entry(flash, 'flash')], ''],
    [[entry(flash, 'flash'), entry(boot, 'bootloader')], 'Upload one full flash image, or the three build files, not both.'],
    [[entry(firmware, 'firmware'), entry(firmware, 'firmware')], 'Two files are set as Application. Change one.'],
    [[entry(firmware, 'firmware'), entry(boot, 'bootloader')], 'Partition table missing. Add partitions.bin, or upload one full flash image.'],
    [[entry(partitions, 'partitions'), entry(firmware, 'firmware')], 'Boot loader missing. Add bootloader.bin, or upload one full flash image.'],
    [[entry(boot, 'bootloader'), entry(partitions, 'partitions')], 'Application missing. Add firmware.bin, or upload one full flash image.'],
    [[entry(boot, 'bootloader'), entry(partitions, 'partitions'), entry(firmware, 'firmware')], ''],
  ] as [{ probe: UploadProbe; role: UploadRole | null }[], string][])('validates a file set', (files, result) => {
    expect(checkSet(files)).toBe(result)
  })

  it('probes bytes at the requested offsets and skips short reads', async () => {
    const bytes = new Uint8Array(0x8002)
    const at0 = header(13)
    const at1000 = header(0)
    bytes.set(at0); bytes.set(at1000, 0x1000); bytes.set([5, 6], 0x8000)
    expect(await probeFile(Object.assign(new Blob([bytes]), { name: 'test.bin' }))).toEqual(probe('test.bin', bytes.length, at0, at1000, [5, 6]))
    expect(await probeFile(Object.assign(new Blob([new Uint8Array([1])]), { name: 'short' }))).toEqual(probe('short', 1))
  })
})
