export type UploadRole = 'bootloader' | 'partitions' | 'firmware' | 'flash'
export type UploadProbe = { name: string; size: number; at0: number[]; at1000: number[]; at8000: number[] }
export type UploadPayload = { flash: Uint8Array } | { bootloader: Uint8Array; partitions: Uint8Array; firmware: Uint8Array }
type UploadTarget = { target: string; flashBytes: number }

export const ROLE_WORDS: Record<UploadRole, string> = {
  bootloader: 'Boot loader',
  partitions: 'Partition table',
  firmware: 'Application',
  flash: 'Full flash image',
}

const CLASSIC = { family: 'ESP32', chip: 0, bootHeader: 'at1000', bootloaderMax: 28671 } as const
const C6 = { family: 'ESP32-C6', chip: 13, bootHeader: 'at0', bootloaderMax: 0x8000 } as const
const layoutFor = (target: string) => target === 'esp32-c6-mini-1-n4' ? C6 : CLASSIC
const IMAGE_MAGIC = 0xe9
const IMAGE_HEADER_BYTES = 24
const PARTITIONS_OFFSET = 0x8000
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

function imageChip(header: number[]): number | null {
  if (header.length < IMAGE_HEADER_BYTES || header[0] !== IMAGE_MAGIC
      || header[1] < 1 || header[1] > 16 || (header[23] !== 0 && header[23] !== 1)) return null
  return header[12] | (header[13] << 8)
}

export function guessRole(probe: UploadProbe, { target, flashBytes }: UploadTarget): UploadRole | null {
  if (probe.size === flashBytes) return 'flash'
  if (isPartition(probe.at0)) return 'partitions'
  if (probe.at0[0] === IMAGE_MAGIC) return probe.size <= layoutFor(target).bootloaderMax ? 'bootloader' : 'firmware'
  const name = probe.name.toLowerCase()
  if (name.includes('bootloader')) return 'bootloader'
  if (name.includes('partition')) return 'partitions'
  if (name.includes('firmware') || name.includes('app')) return 'firmware'
  return null
}

export function checkFile(probe: UploadProbe, role: UploadRole, { target, flashBytes }: UploadTarget): string {
  const { name, size, at0 } = probe
  const layout = layoutFor(target)
  if (role === 'partitions') {
    return isPartition(at0) && size <= PARTITIONS_MAX ? '' : `${name} does not look like an ESP32 partition table.`
  }
  if (role === 'flash' && size !== flashBytes) {
    return `${name} is ${formatBytes(size)}. A full flash image for this module must be exactly ${formatBytes(flashBytes)}.`
  }

  const header = role === 'flash' ? probe[layout.bootHeader] : at0
  const chip = imageChip(header)
  const wrongFlashOffset = role === 'flash' && (layout === CLASSIC
    ? imageChip(at0) === C6.chip
    : chip === null && imageChip(probe.at1000) === CLASSIC.chip)
  if (wrongFlashOffset || (chip !== null && chip !== layout.chip)) {
    return `${name} is for a different chip. Use firmware built for ${layout.family}.`
  }

  // Classic uploads have historically accepted magic-only headers; C6 requires a full header.
  const hasHeader = layout === C6 ? chip !== null : header[0] === IMAGE_MAGIC
  const malformed = `${name} does not look like an ${layout.family}`
  if (role === 'flash' && (!hasHeader || !isPartition(probe.at8000))) return `${malformed} flash image.`
  if (role === 'bootloader' && (!hasHeader || size > layout.bootloaderMax)) return `${malformed} boot loader.`
  if (role === 'firmware') {
    if (!hasHeader) return `${malformed} application.`
    if (size >= flashBytes - APPLICATION_OFFSET) return `${name} is too large for this module's flash.`
  }
  return ''
}

export function checkSet(files: { probe: UploadProbe; role: UploadRole | null }[]): string {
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
  const read = async (offset: number, length: number) => file.size < offset + 2
    ? []
    : Array.from(new Uint8Array(await file.slice(offset, offset + length).arrayBuffer()))
  const [at0, at1000, at8000] = await Promise.all([
    read(0, IMAGE_HEADER_BYTES), read(0x1000, IMAGE_HEADER_BYTES), read(PARTITIONS_OFFSET, 2),
  ])
  return { name: file.name, size: file.size, at0, at1000, at8000 }
}
