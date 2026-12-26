import { fromBase64, plainText, splitUnfinishedEscape } from './labSerial'

/** So much of the text is held and shown at once, and asked for in one request. */
export const SERIAL_PART_BYTES = 256 * 1024
/** Read before a part to know whether it begins inside a control sequence. */
export const LEAD_BYTES = 1024
/** A character has at most so many bytes after its first. A part reads them, so that none is cut in two. */
const REST_OF_CHARACTER_BYTES = 3
const PART_STRIDE_BYTES = SERIAL_PART_BYTES - LEAD_BYTES - REST_OF_CHARACTER_BYTES
const BLOCK_BYTES = 8 * 1024
const NEWLINE = 10

/** `escape` is the control sequence that the block begins in, which its text goes on with. */
export type SerialBlock = { from: number; bytes: Uint8Array; escape: string }
/**
 * The newest text of a run, by its place in the whole. Only the last block is ever replaced, so nobody has to decode or
 * draw the others again.
 */
export type SerialTail = { blocks: SerialBlock[]; next: number }

export const EMPTY_TAIL: SerialTail = { blocks: [], next: 0 }

/** Adds an answer of the server, or jumps to the newest text if more is missing than the page holds. */
export function nextTail(tail: SerialTail, answer: { data: string; next: number; bytes: number }): SerialTail {
  const newest = answer.bytes - SERIAL_PART_BYTES - LEAD_BYTES
  if (answer.next < newest) return { blocks: [], next: newest }
  return appendSerial(tail, tail.next, fromBase64(answer.data))
}

/** Text that does not begin where the tail ends replaces it. */
export function appendSerial(tail: SerialTail, from: number, bytes: Uint8Array): SerialTail {
  if (!bytes.length) return tail
  const last = from === tail.next ? tail.blocks[tail.blocks.length - 1] : undefined
  const open = last ? { ...last, bytes: joined(last.bytes, bytes) } : firstBlock(from, bytes)
  const blocks = [...(last ? tail.blocks.slice(0, -1) : []), ...splitBlocks(open)]
  const next = from + bytes.length
  while (blocks.length > 1 && next - blocks[1].from >= SERIAL_PART_BYTES) blocks.shift()
  return { blocks, next }
}

function joined(one: Uint8Array, other: Uint8Array): Uint8Array {
  const result = new Uint8Array(one.length + other.length)
  result.set(one)
  result.set(other, one.length)
  return result
}

/** In the middle of a text, what comes before the first whole line only tells how the text goes on. */
function firstBlock(from: number, bytes: Uint8Array): SerialBlock {
  if (!from) return { from, bytes, escape: '' }
  const line = bytes.subarray(0, LEAD_BYTES).indexOf(NEWLINE) + 1
  const lead = line || Math.min(LEAD_BYTES, bytes.length)
  const start = lead < bytes.length ? lead + orphanedBytes(bytes.subarray(lead)) : lead
  return { from: from + start, bytes: bytes.slice(start), escape: splitUnfinishedEscape(decode(bytes.subarray(0, start))).escape }
}

function splitBlocks({ from, bytes, escape }: SerialBlock): SerialBlock[] {
  const blocks: SerialBlock[] = []
  let start = 0
  let open = escape
  while (bytes.length - start > BLOCK_BYTES) {
    const end = blockEnd(bytes, start)
    const block = { from: from + start, bytes: bytes.slice(start, end), escape: open }
    blocks.push(block)
    open = splitUnfinishedEscape(open + decode(block.bytes)).escape
    start = end
  }
  blocks.push({ from: from + start, bytes: bytes.slice(start), escape: open })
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
  for (let count = 1; count <= REST_OF_CHARACTER_BYTES && count <= bytes.length; count++) {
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
  while (count < REST_OF_CHARACTER_BYTES && count < bytes.length && isContinuation(bytes[count])) count++
  return count
}

function decode(bytes: Uint8Array): string {
  return new TextDecoder().decode(bytes)
}

const texts = new WeakMap<Uint8Array, string>()

export function blockText({ bytes, escape }: SerialBlock): string {
  let text = texts.get(bytes)
  if (text === undefined) {
    text = plainText(splitUnfinishedEscape(escape + decode(bytes)).whole)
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

/** The bytes to ask for to show a part. Parts are counted from 1. */
export function partRange(part: number): { after: number; limit: number } {
  return { after: Math.max(0, (part - 1) * PART_STRIDE_BYTES - LEAD_BYTES), limit: SERIAL_PART_BYTES }
}

/**
 * The text of a part from its bytes. A character that is cut belongs to the part where it begins, a control sequence to
 * the one where it ends.
 */
export function partText(part: number, bytes: Uint8Array): string {
  const lead = part > 1 ? LEAD_BYTES : 0
  const start = lead + (lead ? orphanedBytes(bytes.subarray(lead)) : 0)
  let end = Math.min(bytes.length, lead + PART_STRIDE_BYTES)
  while (end < bytes.length && isContinuation(bytes[end])) end++
  const text = splitUnfinishedEscape(decode(bytes.subarray(0, start))).escape + decode(bytes.subarray(start, end))
  return end < bytes.length ? splitUnfinishedEscape(text).whole : text
}
