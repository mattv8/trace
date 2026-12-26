import { plainText } from './labSerial'

/** So much of the text is held and shown at once. */
export const SERIAL_PART_BYTES = 256 * 1024
/** Parts overlap by the bytes that one character may take, so that none is cut in two. */
const PART_STRIDE_BYTES = SERIAL_PART_BYTES - 4
const BLOCK_BYTES = 8 * 1024
const NEWLINE = 10

/** Only the last block of a tail is ever replaced, so nobody has to decode or draw the others again. */
export type SerialBlock = { from: number; bytes: Uint8Array }
/** The newest text of a run, by its place in the whole. */
export type SerialTail = { blocks: SerialBlock[]; next: number }

export const EMPTY_TAIL: SerialTail = { blocks: [], next: 0 }

/** Text that does not begin where the tail ends replaces it. */
export function appendSerial(tail: SerialTail, from: number, bytes: Uint8Array): SerialTail {
  if (!bytes.length) return tail
  const goesOn = from === tail.next && tail.blocks.length > 0
  const open = goesOn ? tail.blocks[tail.blocks.length - 1] : { from, bytes: new Uint8Array() }
  const blocks = goesOn ? tail.blocks.slice(0, -1) : []
  const next = from + bytes.length
  blocks.push(...splitBlocks(open.from, joined(open.bytes, bytes)))
  while (blocks.length > 1 && next - blocks[1].from >= SERIAL_PART_BYTES) blocks.shift()
  return { blocks, next }
}

function joined(one: Uint8Array, other: Uint8Array): Uint8Array {
  const result = new Uint8Array(one.length + other.length)
  result.set(one)
  result.set(other, one.length)
  return result
}

function splitBlocks(from: number, bytes: Uint8Array): SerialBlock[] {
  const blocks: SerialBlock[] = []
  let start = 0
  while (bytes.length - start > BLOCK_BYTES) {
    const end = blockEnd(bytes, start)
    blocks.push({ from: from + start, bytes: bytes.slice(start, end) })
    start = end
  }
  blocks.push({ from: from + start, bytes: bytes.slice(start) })
  return blocks
}

/** After a line if there is one, else before a character. */
function blockEnd(bytes: Uint8Array, start: number): number {
  const line = bytes.lastIndexOf(NEWLINE, start + BLOCK_BYTES - 1)
  if (line >= start) return line + 1
  return start + BLOCK_BYTES - unfinishedBytes(bytes.subarray(start, start + BLOCK_BYTES))
}

function isContinuation(byte: number): boolean {
  return (byte & 0xc0) === 0x80
}

/** The bytes at the end that belong to a character whose rest is missing. */
function unfinishedBytes(bytes: Uint8Array): number {
  for (let count = 1; count <= 3 && count <= bytes.length; count++) {
    const byte = bytes[bytes.length - count]
    if (isContinuation(byte)) continue
    const length = byte >= 0xf0 ? 4 : byte >= 0xe0 ? 3 : byte >= 0xc0 ? 2 : 1
    return length > count ? count : 0
  }
  return 0
}

/** The bytes at the start that belong to a character whose beginning is missing. */
function orphanedBytes(bytes: Uint8Array): number {
  let count = 0
  while (count < 3 && count < bytes.length && isContinuation(bytes[count])) count++
  return count
}

const texts = new WeakMap<Uint8Array, string>()

export function blockText({ from, bytes }: SerialBlock): string {
  let text = texts.get(bytes)
  if (text === undefined) {
    text = plainText(new TextDecoder().decode(from ? bytes.subarray(orphanedBytes(bytes)) : bytes))
    texts.set(bytes, text)
  }
  return text
}

export function heldBytes(tail: SerialTail): number {
  return tail.blocks.length ? tail.next - tail.blocks[0].from : 0
}

export function partCount(totalBytes: number): number {
  return totalBytes <= SERIAL_PART_BYTES ? 1 : Math.ceil(totalBytes / PART_STRIDE_BYTES)
}

/** Parts are counted from 1. */
export function partStart(part: number): number {
  return (part - 1) * PART_STRIDE_BYTES
}

/** The text of a part, with the character that begins in it and ends in the next. */
export function partText(part: number, bytes: Uint8Array): string {
  const start = part > 1 ? orphanedBytes(bytes) : 0
  let end = Math.min(bytes.length, PART_STRIDE_BYTES)
  while (end < bytes.length && end < PART_STRIDE_BYTES + 3 && isContinuation(bytes[end])) end++
  return new TextDecoder().decode(bytes.subarray(start, end))
}
