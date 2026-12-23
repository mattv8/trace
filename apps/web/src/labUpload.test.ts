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

describe('firmware upload', () => {
  it.each([[3072, '3072 B'], [18_720, '18.3 KiB'], [3_355_443, '3.2 MiB'], [flashBytes, '4 MiB']])('formats %i bytes', (bytes, result) => {
    expect(formatBytes(bytes)).toBe(result)
  })

  it.each([
    [flash, 'flash'], [boot, 'bootloader'], [partitions, 'partitions'], [firmware, 'firmware'],
    [probe('app.bin', 8, [0]), 'firmware'], [probe('BOOTLOADER.bin', 8), 'bootloader'],
    [probe('PARTITION.bin', 8), 'partitions'], [probe('unknown.bin', 8), null],
    [probe('x', 28671, [0xe9]), 'bootloader'], [probe('x', 28672, [0xe9]), 'firmware'],
  ] as const)('guesses %s', (file, role) => expect(guessRole(file, flashBytes)).toBe(role))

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
    expect(checkFile(file, role, flashBytes)).toBe(result)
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
    expect(checkSet(files, flashBytes)).toBe(result)
  })

  it('probes bytes at the requested offsets and skips short reads', async () => {
    const bytes = new Uint8Array(0x8002)
    bytes.set([1, 2]); bytes.set([3, 4], 0x1000); bytes.set([5, 6], 0x8000)
    expect(await probeFile(Object.assign(new Blob([bytes]), { name: 'test.bin' }))).toEqual(probe('test.bin', bytes.length, [1, 2], [3, 4], [5, 6]))
    expect(await probeFile(Object.assign(new Blob([new Uint8Array([1])]), { name: 'short' }))).toEqual(probe('short', 1))
  })
})
