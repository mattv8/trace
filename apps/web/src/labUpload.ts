import type { FirmwareUploadFormatProfile } from './firmwareLive'

export type UploadRole = 'bootloader' | 'partitions' | 'firmware' | 'flash' | 'elf' | 'raw'
export type UploadProbe = { name: string; size: number; at0: number[]; at1000: number[]; at8000: number[]; head?: Uint8Array }
export type UploadPayload = { flash: Uint8Array } | { bootloader: Uint8Array; partitions: Uint8Array; firmware: Uint8Array }
export type UploadTarget = { target: string; flashBytes: number; upload?: FirmwareUploadFormatProfile }

export const ROLE_WORDS: Record<UploadRole, string> = {
  bootloader: 'Boot loader',
  partitions: 'Partition table',
  firmware: 'Application',
  flash: 'Full flash image',
  elf: 'ELF file',
  raw: 'Raw flash image',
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

export const isSingleFileUpload = (upload?: FirmwareUploadFormatProfile): boolean => upload?.mode === 'single'
export const uploadAccept = (upload?: FirmwareUploadFormatProfile): string => upload?.accept ?? '.bin,application/octet-stream'

function singleFormats(upload: FirmwareUploadFormatProfile): string[] {
  return upload.roles.map(role => ({ elf: 'one .elf file', raw: 'one raw .bin flash image' })[role])
}

export function uploadPickerPrompt({ flashBytes, upload }: UploadTarget): string {
  if (!upload) return `or drop bootloader.bin, partitions.bin and firmware.bin here, or one full flash image of ${formatBytes(flashBytes)}`
  const formats = singleFormats(upload)
  return `or drop ${formats.join(' here, or ')}${formats.length === 1 ? ' here' : ''} of up to ${formatBytes(upload.max_flash_bytes)}`
}

export function emptyDeviceUploadPrompt(upload?: FirmwareUploadFormatProfile): string {
  if (!upload) return 'No firmware for this revision. Upload the boot loader, partition table and application, or one full flash image.'
  return `No firmware for this revision. Upload ${singleFormats(upload).map((text, index) => index ? text.replace(/^one /, '') : text).join(' or ')}.`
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

const isElf = (bytes: ArrayLike<number>) => [0x7f, 0x45, 0x4c, 0x46].every((value, index) => bytes[index] === value)
const isUf2 = (bytes: ArrayLike<number>) => [0x55, 0x46, 0x32, 0x0a, 0x57, 0x51, 0x5d, 0x9e].every((value, index) => bytes[index] === value)

function validStack(sp: number, upload: FirmwareUploadFormatProfile): boolean {
  const base = upload.sram_base ?? 0
  return sp % 4 === 0 && sp >= base + 4 && sp <= base + (upload.sram_bytes ?? 0)
}

function vectorError(probe: UploadProbe, upload: FirmwareUploadFormatProfile, bytes: Uint8Array, span: number, raw: boolean): string {
  const malformed = `${probe.name} does not look like an ${upload.family} ${raw ? 'flash image' : 'ELF file'}.`
  if (bytes.length < 8) return malformed
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  const sp = view.getUint32(0, true)
  const reset = view.getUint32(4, true)
  const base = upload.flash_base ?? 0
  // The server pads an odd-length image with one 0xFF byte before reading its vectors.
  const paddedSpan = span + span % 2
  if (raw && validStack(sp, upload) && (reset & 1) && reset >= base + paddedSpan && reset < base + 0x01000000) {
    return `${probe.name} is not built to start at 0x${base.toString(16).padStart(8, '0')}. Upload the .elf file instead.`
  }
  return validStack(sp, upload) && (reset & 1) === 1 && reset >= base + 9
    && reset <= base + paddedSpan - 1 && (reset & ~1) - base + 2 <= paddedSpan ? '' : malformed
}

function checkElf(probe: UploadProbe, upload: FirmwareUploadFormatProfile): string {
  const { name, size } = probe
  const malformed = `${name} does not look like an ${upload.family} ELF file.`
  const addresses = `${name} uses addresses that this chip does not have. Use firmware built for ${upload.family}.`
  if (size > upload.max_transfer_bytes) return `${name} is ${formatBytes(size)}. Firmware uploads for this chip can be at most ${formatBytes(upload.max_transfer_bytes)}.`
  const bytes = probe.head ?? Uint8Array.from(probe.at0)
  if (bytes.length < 52 || !isElf(bytes) || bytes[4] !== 1 || bytes[5] !== 1 || bytes[6] !== 1) return malformed
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  if (view.getUint16(16, true) !== 2 || view.getUint32(20, true) !== 1) return malformed
  if (view.getUint16(18, true) !== 40) return `${name} is for a different chip. Use firmware built for ${upload.family}.`
  const offset = view.getUint32(28, true)
  const entrySize = view.getUint16(42, true)
  const count = view.getUint16(44, true)
  if (entrySize !== 32 || count < 1 || count > 64 || offset + count * entrySize > bytes.length) return malformed
  const flash = upload.flash_base ?? 0
  const sram = upload.sram_base ?? 0
  const segments: { start: number; end: number; offset: number }[] = []
  let loaded = 0
  for (let i = 0; i < count; i++) {
    const at = offset + i * entrySize
    if (view.getUint32(at, true) !== 1) continue
    const fileOffset = view.getUint32(at + 4, true)
    const vaddr = view.getUint32(at + 8, true)
    const paddr = view.getUint32(at + 12, true)
    const fileSize = view.getUint32(at + 16, true)
    const memSize = view.getUint32(at + 20, true)
    if (!memSize) continue
    if (fileSize > memSize || fileOffset + fileSize > size || fileOffset + fileSize > bytes.length) return malformed
    const inFlash = vaddr >= flash && vaddr + memSize <= flash + upload.max_flash_bytes
    const inSram = vaddr >= sram && vaddr + memSize <= sram + (upload.sram_bytes ?? 0)
    if (!inFlash && !inSram) return addresses
    if (!fileSize) continue
    if (paddr < flash || paddr + fileSize > flash + upload.max_flash_bytes) return addresses
    if (segments.some(segment => paddr < segment.end && paddr + fileSize > segment.start)) return addresses
    segments.push({ start: paddr, end: paddr + fileSize, offset: fileOffset })
    loaded += fileSize
  }
  if (loaded > upload.max_flash_bytes) return `${name} loads ${formatBytes(loaded)} into flash. Firmware for this chip can be at most ${formatBytes(upload.max_flash_bytes)}.`
  const vector = new Uint8Array(8)
  for (let index = 0; index < vector.length; index++) {
    const segment = segments.find(item => item.start <= flash + index && item.end > flash + index)
    if (!segment) return malformed
    vector[index] = bytes[segment.offset + flash + index - segment.start]
  }
  const span = Math.max(...segments.map(segment => segment.end)) - flash
  return vectorError(probe, upload, vector, span, false)
}

function checkSingleFile(probe: UploadProbe, role: UploadRole, upload: FirmwareUploadFormatProfile): string {
  const { name, size } = probe
  const bytes = probe.head ?? Uint8Array.from(probe.at0)
  if (/^\s*:[0-9A-Fa-f]{8,}\r?\n/.test(new TextDecoder().decode(bytes.subarray(0, 128)))) return `${name} is an Intel HEX file. Upload the .elf or .bin file from the same build.`
  if (isUf2(bytes)) return `${name} is a UF2 file. Upload the .elf or .bin file from the same build.`
  if (imageChip(Array.from(bytes.subarray(0, 24))) !== null) return `${name} is for a different chip. Use firmware built for ${upload.family}.`
  if (role === 'elf') return checkElf(probe, upload)
  if (size > upload.max_flash_bytes) return `${name} is ${formatBytes(size)}. Firmware for this chip can be at most ${formatBytes(upload.max_flash_bytes)}.`
  return vectorError(probe, upload, bytes, size, true)
}

export function guessRole(probe: UploadProbe, { target, flashBytes, upload }: UploadTarget): UploadRole | null {
  if (isSingleFileUpload(upload)) {
    if (isElf(probe.at0) && upload?.roles.includes('elf')) return 'elf'
    return 'raw'
  }
  if (probe.size === flashBytes) return 'flash'
  if (isPartition(probe.at0)) return 'partitions'
  if (probe.at0[0] === IMAGE_MAGIC) return probe.size <= layoutFor(target).bootloaderMax ? 'bootloader' : 'firmware'
  const name = probe.name.toLowerCase()
  if (name.includes('bootloader')) return 'bootloader'
  if (name.includes('partition')) return 'partitions'
  if (name.includes('firmware') || name.includes('app')) return 'firmware'
  return null
}

export function checkFile(probe: UploadProbe, role: UploadRole, { target, flashBytes, upload }: UploadTarget): string {
  if (upload?.mode === 'single') return checkSingleFile(probe, role, upload)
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

export function checkSet(files: { probe: UploadProbe; role: UploadRole | null }[], target?: UploadTarget): string {
  if (!files.length) return 'Choose the firmware files.'
  if (target?.upload?.mode === 'single') return files.length > 1 ? `Upload one firmware file, not ${files.length}. Choose it again.` : ''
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
  if (isElf(at0) || isUf2(at0)) {
    const head = new Uint8Array(await file.slice(0, Math.min(file.size, 4 * 1024 * 1024)).arrayBuffer())
    return { name: file.name, size: file.size, at0, at1000, at8000, head }
  }
  const prefix = new Uint8Array(await file.slice(0, 128).arrayBuffer())
  if (/^\s*:[0-9A-Fa-f]{8,}\r?\n/.test(new TextDecoder().decode(prefix))) {
    return { name: file.name, size: file.size, at0, at1000, at8000, head: prefix }
  }
  return { name: file.name, size: file.size, at0, at1000, at8000 }
}
