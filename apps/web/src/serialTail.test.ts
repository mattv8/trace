import { describe, expect, it } from 'vitest'
import { appendSerial, blockText, EMPTY_TAIL, heldBytes, partCount, partStart, partText, SERIAL_PART_BYTES, type SerialTail } from './serialTail'

const encode = (text: string) => new TextEncoder().encode(text)
const text = (tail: SerialTail) => tail.blocks.map(blockText).join('')

describe('the newest text', () => {
  it('grows by pieces that may cut a character', () => {
    const [start, end] = [encode('hé').slice(0, 2), encode('hé').slice(2)]
    const tail = appendSerial(appendSerial(EMPTY_TAIL, 0, start), 2, end)
    expect(text(tail)).toBe('hé')
    expect(heldBytes(tail)).toBe(3)
  })

  it('replaces only its last block, and ends the others after a line', () => {
    const line = 'status ok, door closed é\n'
    let tail = appendSerial(EMPTY_TAIL, 0, encode(line.repeat(1000)))
    const before = tail.blocks
    tail = appendSerial(tail, tail.next, encode(line))
    expect(before.length).toBeGreaterThan(2)
    expect(tail.blocks.slice(0, before.length - 1)).toEqual(before.slice(0, -1))
    expect(tail.blocks[0]).toBe(before[0])
    expect(before.slice(0, -1).every(block => blockText(block).endsWith('\n'))).toBe(true)
    expect(text(tail)).toBe(line.repeat(1001))
  })

  it('cuts text without lines between characters', () => {
    const tail = appendSerial(EMPTY_TAIL, 0, encode(`a${'é'.repeat(20_000)}`))
    expect(text(tail)).toBe(`a${'é'.repeat(20_000)}`)
  })

  it('holds the last 256 KiB and little more', () => {
    const line = 'x'.repeat(99) + '\n'
    let tail = EMPTY_TAIL
    for (let index = 0; index < 100; index++) tail = appendSerial(tail, tail.next, encode(line.repeat(100)))
    expect(tail.next).toBe(1_000_000)
    expect(heldBytes(tail)).toBeGreaterThanOrEqual(SERIAL_PART_BYTES)
    expect(heldBytes(tail)).toBeLessThan(SERIAL_PART_BYTES + 16 * 1024)
  })

  it('starts anew behind a gap', () => {
    const tail = appendSerial(appendSerial(EMPTY_TAIL, 0, encode('old')), 100, encode('new'))
    expect([text(tail), tail.next, tail.blocks[0].from]).toEqual(['new', 103, 100])
  })
})

describe('parts of a long text', () => {
  it('show every character once', () => {
    const bytes = encode(`ab${'€'.repeat(200_000)}`)
    const count = partCount(bytes.length)
    const parts = Array.from({ length: count }, (_, index) => partText(index + 1, bytes.slice(partStart(index + 1), partStart(index + 1) + SERIAL_PART_BYTES)))
    expect(count).toBe(3)
    expect(parts.join('')).toBe(`ab${'€'.repeat(200_000)}`)
  })

  it('are only made of a text that is longer than one', () => {
    expect([0, 1, SERIAL_PART_BYTES, SERIAL_PART_BYTES + 1].map(partCount)).toEqual([1, 1, 1, 2])
  })
})
