export type UploadRole = 'bootloader' | 'partitions' | 'firmware' | 'flash'
export type UploadProbe = { name: string; size: number; at0: number[]; at1000: number[]; at8000: number[] }
export type UploadPayload = { flash: Uint8Array } | { bootloader: Uint8Array; partitions: Uint8Array; firmware: Uint8Array }

export const ROLE_WORDS: Record<UploadRole, string> = {
  bootloader: 'Boot loader',
  partitions: 'Partition table',
  firmware: 'Application',
  flash: 'Full flash image',
}

const BOOTLOADER_MAX = 28671
const PARTITIONS_MAX = 3072
const APPLICATION_OFFSET = 0x10000
const parts = ['bootloader', 'partitions', 'firmware'] as const
const fileNames: Record<(typeof parts)[number], string> = {
  bootloader: 'bootloader.bin', partitions: 'partitions.bin', firmware: 'firmware.bin',
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024 && bytes <= PARTITIONS_MAX) return `${bytes} B`
  const unit = bytes < 1024 * 1024 ? 1024 : 1024 * 1024
  return `${Number((bytes / unit).toFixed(1))} ${unit === 1024 ? 'KiB' : 'MiB'}`
}

const isPartition = (bytes: number[]) => bytes[0] === 0xaa && bytes[1] === 0x50

export function guessRole(probe: UploadProbe, flashBytes: number): UploadRole | null {
  if (probe.size === flashBytes) return 'flash'
  if (isPartition(probe.at0)) return 'partitions'
  if (probe.at0[0] === 0xe9) return probe.size <= BOOTLOADER_MAX ? 'bootloader' : 'firmware'
  const name = probe.name.toLowerCase()
  if (name.includes('bootloader')) return 'bootloader'
  if (name.includes('partition')) return 'partitions'
  if (name.includes('firmware') || name.includes('app')) return 'firmware'
  return null
}

export function checkFile(probe: UploadProbe, role: UploadRole, flashBytes: number): string {
  const { name, size, at0 } = probe
  if (role === 'flash') {
    if (size !== flashBytes) return `${name} is ${formatBytes(size)}. A full flash image for this module must be exactly ${formatBytes(flashBytes)}.`
    if (probe.at1000[0] !== 0xe9 || !isPartition(probe.at8000)) return `${name} does not look like an ESP32 flash image.`
  }
  if (role === 'bootloader' && (at0[0] !== 0xe9 || size > BOOTLOADER_MAX)) return `${name} does not look like an ESP32 boot loader.`
  if (role === 'partitions' && (!isPartition(at0) || size > PARTITIONS_MAX)) return `${name} does not look like an ESP32 partition table.`
  if (role === 'firmware') {
    if (at0[0] !== 0xe9) return `${name} does not look like an ESP32 application.`
    if (size >= flashBytes - APPLICATION_OFFSET) return `${name} is too large for this module's flash.`
  }
  return ''
}

export function checkSet(files: { probe: UploadProbe; role: UploadRole | null }[], _flashBytes: number): string {
  if (!files.length) return 'Choose the firmware files.'
  const unknown = files.find(file => !file.role)
  if (unknown) return `Can't tell what ${unknown.probe.name} is. Choose its type.`
  if (files.some(file => file.role === 'flash')) {
    return files.length === 1 ? '' : 'Upload one full flash image, or the three build files, not both.'
  }
  for (const role of parts) {
    if (files.filter(file => file.role === role).length > 1) return `Two files are set as ${ROLE_WORDS[role]}. Change one.`
  }
  for (const role of parts) {
    if (!files.some(file => file.role === role)) return `${ROLE_WORDS[role]} missing. Add ${fileNames[role]}, or upload one full flash image.`
  }
  return ''
}

export async function probeFile(file: Blob & { name: string }): Promise<UploadProbe> {
  const read = async (offset: number) => file.size < offset + 2
    ? []
    : Array.from(new Uint8Array(await file.slice(offset, offset + 2).arrayBuffer()))
  const [at0, at1000, at8000] = await Promise.all([read(0), read(0x1000), read(0x8000)])
  return { name: file.name, size: file.size, at0, at1000, at8000 }
}
