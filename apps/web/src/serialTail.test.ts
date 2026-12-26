import { describe, expect, it } from 'vitest'
import { plainText } from './labSerial'
import { appendSerial, blockText, EMPTY_TAIL, heldBytes, LEAD_BYTES, partCount, partRange, partText, SERIAL_PART_BYTES, type SerialTail } from './serialTail'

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
    const tail = appendSerial(appendSerial(EMPTY_TAIL, 0, encode('old')), 100, encode('cut\nnew'))
    expect([text(tail), tail.next, tail.blocks[0].from]).toEqual(['new', 107, 104])
  })

  it('knows a control sequence that is cut between blocks, answers or at a jump', () => {
    const cut = `${'x'.repeat(8190)}\x1b[31mB\x1b[0m`
    expect(text(appendSerial(EMPTY_TAIL, 0, encode(cut)))).toBe(`${'x'.repeat(8190)}B`)
    for (const [first, second] of [['a\x1b', '[31mb'], ['a\x1b[3', '1mb'], ['a\x1b]0;ti', 'tle\x07b'], ['a\x1b]0;title\x1b', '\\b']]) {
      const start = appendSerial(EMPTY_TAIL, 0, encode(first))
      expect(text(start)).toBe('a')
      expect(text(appendSerial(start, start.next, encode(second)))).toBe('ab')
    }
    expect(text(appendSerial(EMPTY_TAIL, 5000, encode(`${'x'.repeat(LEAD_BYTES - 2)}\x1b[31mB`)))).toBe('B')
  })

  it('begins with a whole character after a jump', () => {
    expect(text(appendSerial(EMPTY_TAIL, 5000, encode(`${'x'.repeat(LEAD_BYTES - 1)}€uro`)))).toBe('uro')
  })

  it('leaves out a control sequence that goes on over many blocks', () => {
    const title = `a\x1b]0;${'t'.repeat(40_000)}`
    expect(text(appendSerial(EMPTY_TAIL, 0, encode(title)))).toBe('a')
    expect(text(appendSerial(EMPTY_TAIL, 0, encode(`${title}\x07b`)))).toBe('ab')
  })
})

describe('parts of a long text', () => {
  const partsOf = (whole: string) => {
    const bytes = encode(whole)
    return Array.from({ length: partCount(bytes.length) }, (_, index) => {
      const { after, limit } = partRange(index + 1)
      return partText(index + 1, bytes.slice(after, after + limit))
    })
  }

  it('leave out control sequences that are cut between them', () => {
    const stride = partRange(2).after + LEAD_BYTES
    for (let before = 0; before <= 5; before++) {
      const parts = partsOf(`${'x'.repeat(stride - before)}\x1b[31mB\x1b[0m${'y'.repeat(9000)}`)
      expect(parts.map(plainText).join('')).toBe(`${'x'.repeat(stride - before)}B${'y'.repeat(9000)}`)
      expect(parts.join('')).toContain('\x1b[31mB')
    }
  })

  it('show every character once', () => {
    const parts = partsOf(`ab${'€'.repeat(200_000)}`)
    expect(parts).toHaveLength(3)
    expect(parts.join('')).toBe(`ab${'€'.repeat(200_000)}`)
  })

  it('are only made of a text that is longer than one', () => {
    expect([0, 1, SERIAL_PART_BYTES, SERIAL_PART_BYTES + 1].map(partCount)).toEqual([1, 1, 1, 2])
  })
})
