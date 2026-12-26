import { Fragment, memo } from 'react'
import type { ReactElement, ReactNode } from 'react'
import './noteText.css'

type Block =
  | { kind: 'heading'; text: string; level: number }
  | { kind: 'paragraph'; lines: string[] }
  | { kind: 'list'; ordered: boolean; start: number; items: string[][] }

interface Item { ordered: boolean; start: number; text: string }
interface CodeSpan { end: number; content: string }
interface Anchor { end: number; label: string; href: string }

const HEADING = /^(#{1,6}) (?=\S)(.*)$/
const BULLET = /^[ \t]*[-*] (?=\S)(.*)$/
const NUMBERED = /^[ \t]*(\d{1,9})[.)] (?=\S)(.*)$/
const LINK = /\[([^[\]]+)\]\(([^\s()[\]]+)\)/y
const AUTOLINK = /https?:\/\/\S*?(?=https?:\/\/|\s|$)/iy
const TRAILING_PUNCTUATION = '.,;:!?'

export const NoteText = memo(function NoteText({ text, headings = false }: { text: string; headings?: boolean }) {
  return <>{parseBlocks(text).map((block, index) => renderBlock(block, index, headings))}</>
})

function parseBlocks(text: string): Block[] {
  const blocks: Block[] = []
  let current: Block | undefined
  let previousBlank = false
  for (const line of text.split(/\r?\n/)) {
    if (line.trim() === '') {
      if (current?.kind === 'paragraph') current = undefined
      previousBlank = true
      continue
    }
    const afterBlank = previousBlank
    previousBlank = false
    const heading = HEADING.exec(line)
    const item = parseItem(line)
    if (heading) {
      current = undefined
      blocks.push({ kind: 'heading', text: heading[2], level: heading[1].length })
    } else if (item) {
      if (current?.kind === 'list' && current.ordered === item.ordered) {
        current.items.push([item.text])
      } else {
        current = { kind: 'list', ordered: item.ordered, start: item.start, items: [[item.text]] }
        blocks.push(current)
      }
    } else if (current?.kind === 'list' && !afterBlank && /^\s/.test(line)) {
      current.items.at(-1)?.push(line.trim())
    } else if (current?.kind === 'paragraph') {
      current.lines.push(line)
    } else {
      current = { kind: 'paragraph', lines: [line] }
      blocks.push(current)
    }
  }
  return blocks
}

function parseItem(line: string): Item | null {
  const bullet = BULLET.exec(line)
  if (bullet) return { ordered: false, start: 1, text: bullet[1] }
  const numbered = NUMBERED.exec(line)
  if (numbered) return { ordered: true, start: Number(numbered[1]), text: numbered[2] }
  return null
}

function renderBlock(block: Block, index: number, headings: boolean): ReactElement {
  if (block.kind === 'heading') {
    if (headings) return block.level <= 2 ? <h4 key={index}>{inline(block.text)}</h4> : <h5 key={index}>{inline(block.text)}</h5>
    return <p key={index}><strong>{inline(block.text)}</strong></p>
  }
  if (block.kind === 'paragraph') {
    return <p key={index}>{renderLines(block.lines)}</p>
  }
  const items = block.items.map((lines, itemIndex) => <li key={itemIndex}>{renderLines(lines)}</li>)
  return block.ordered
    ? <ol key={index} start={block.start}>{items}</ol>
    : <ul key={index}>{items}</ul>
}

function renderLines(lines: string[]): ReactNode[] {
  return lines.map((line, index) => (
    <Fragment key={index}>
      {index > 0 && <br />}
      {inline(line)}
    </Fragment>
  ))
}

function inline(source: string, allowBold = true): ReactNode[] {
  const code = codeSpans(source)
  const nodes: ReactNode[] = []
  let plain = ''
  let noBoldCloser = !allowBold
  let i = 0

  const pushNode = (node: (key: number) => ReactNode, next: number) => {
    if (plain) nodes.push(plain)
    plain = ''
    nodes.push(node(nodes.length))
    i = next
  }

  while (i < source.length) {
    const span = code.get(i)
    if (span) {
      pushNode(key => <code key={key}>{span.content}</code>, span.end)
      continue
    }
    if (allowBold && !noBoldCloser && source.startsWith('**', i)) {
      const close = findBoldClose(source, i + 2, i + 3, code)
      if (close === -1) {
        noBoldCloser = true
      } else {
        const content = inline(source.slice(i + 2, close), false)
        pushNode(key => <strong key={key}>{content}</strong>, close + 2)
        continue
      }
    }
    if (source[i] === '[') {
      const anchor = anchorAt(source, i, code)
      if (anchor) {
        pushNode(key => anchorElement(key, anchor.href, anchor.label), anchor.end)
        continue
      }
    }
    if (source[i] === 'h' || source[i] === 'H') {
      const address = autolinkAt(source, i, code)
      if (address) {
        pushNode(key => anchorElement(key, address.href, address.href), address.end)
        continue
      }
    }
    plain += source[i]
    i++
  }
  if (plain) nodes.push(plain)
  return nodes
}

function codeSpans(source: string): Map<number, CodeSpan> {
  const spans = new Map<number, CodeSpan>()
  const closerMissing = new Set<number>()
  let i = 0
  while (i < source.length) {
    if (source[i] !== '`') {
      i++
      continue
    }
    const run = backtickRun(source, i)
    if (run > 2 || closerMissing.has(run)) {
      i += run
      continue
    }
    const close = findBacktickRun(source, i + run, run)
    if (close === -1) {
      closerMissing.add(run)
      i += run
      continue
    }
    spans.set(i, { end: close + run, content: source.slice(i + run, close) })
    i = close + run
  }
  return spans
}

function backtickRun(source: string, start: number): number {
  let end = start
  while (source[end] === '`') end++
  return end - start
}

function findBacktickRun(source: string, from: number, run: number): number {
  let position = from
  while (position < source.length) {
    if (source[position] !== '`') {
      position++
      continue
    }
    const length = backtickRun(source, position)
    if (length === run) return position
    position += length
  }
  return -1
}

function findBoldClose(source: string, from: number, minEnd: number, code: Map<number, CodeSpan>): number {
  let position = from
  while (position < source.length) {
    const span = code.get(position)
    if (span) {
      position = span.end
    } else if (position >= minEnd && source.startsWith('**', position)) {
      return position
    } else {
      position++
    }
  }
  return -1
}

function anchorAt(source: string, start: number, code: Map<number, CodeSpan>): Anchor | null {
  LINK.lastIndex = start
  const match = LINK.exec(source)
  if (!match) return null
  const end = start + match[0].length
  if (hasCodeStart(code, start, end) || !isWebAddress(match[2])) return null
  return { end, label: match[1], href: match[2] }
}

function autolinkAt(source: string, start: number, code: Map<number, CodeSpan>): { end: number; href: string } | null {
  AUTOLINK.lastIndex = start
  const match = AUTOLINK.exec(source)
  if (!match) return null
  const regionEnd = start + match[0].length
  if (hasCodeStart(code, start, regionEnd)) return null
  const end = start + trimmedLength(match[0])
  const href = source.slice(start, end)
  return isWebAddress(href) ? { end, href } : null
}

function trimmedLength(address: string): number {
  let parentheses = 0
  let brackets = 0
  for (const character of address) {
    if (character === '(') parentheses++
    if (character === ')') parentheses--
    if (character === '[') brackets++
    if (character === ']') brackets--
  }
  let end = address.length
  while (end > 0) {
    const character = address[end - 1]
    if (TRAILING_PUNCTUATION.includes(character)) {
      end--
    } else if (character === ')' && parentheses < 0) {
      parentheses++
      end--
    } else if (character === ']' && brackets < 0) {
      brackets++
      end--
    } else {
      break
    }
  }
  return end
}

function hasCodeStart(code: Map<number, CodeSpan>, start: number, end: number): boolean {
  for (let position = start + 1; position < end; position++) {
    if (code.has(position)) return true
  }
  return false
}

function isWebAddress(href: string): boolean {
  try {
    const { protocol } = new URL(href)
    return protocol === 'http:' || protocol === 'https:'
  } catch {
    return false
  }
}

function anchorElement(key: number, href: string, label: string): ReactElement {
  return (
    <a key={key} href={href} target="_blank" rel="noopener noreferrer" title={href}>
      {label}
    </a>
  )
}
