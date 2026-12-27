export interface LineChange { kind: 'removed' | 'added'; text: string; section: string | null }

// Bound memory and time when unrelated notes contain many short lines.
const MAX_TABLE_CELLS = 1_000_000
const HEADING = /^(#{1,6}) (?=\S)(.*)$/

function sections(lines: string[]): (string | null)[] {
  let section: string | null = null
  return lines.map(line => {
    const heading = HEADING.exec(line)
    if (heading) section = heading[2].trim()
    return section
  })
}

function readable(line: string): string {
  const heading = HEADING.exec(line)
  if (heading) return heading[2].trim()
  return line.trim().replace(/^(?:[-*]\s+|\d+[.)]\s+)/, '').trim()
}

function commonTable(before: string[], after: string[]): Uint32Array[] {
  const table = Array.from({ length: before.length + 1 }, () => new Uint32Array(after.length + 1))
  for (let i = before.length - 1; i >= 0; i--) {
    for (let j = after.length - 1; j >= 0; j--) {
      table[i][j] = before[i] === after[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1])
    }
  }
  return table
}

function walkChanges(before: string[], after: string[], oldSections: (string | null)[], newSections: (string | null)[]): LineChange[] {
  const result: LineChange[] = []
  function add(kind: LineChange['kind'], line: string, section: string | null) {
    const text = readable(line)
    if (text) result.push({ kind, text, section })
  }
  if (before.length * after.length > MAX_TABLE_CELLS) {
    before.forEach((line, i) => add('removed', line, oldSections[i]))
    after.forEach((line, i) => add('added', line, newSections[i]))
    return result
  }
  const table = commonTable(before, after)
  let i = 0, j = 0
  while (i < before.length || j < after.length) {
    if (i < before.length && j < after.length && before[i] === after[j]) { i++; j++; continue }
    const removed: number[] = [], added: number[] = []
    while (i < before.length || j < after.length) {
      if (i < before.length && j < after.length && before[i] === after[j]) break
      if (i < before.length && (j === after.length || table[i + 1][j] >= table[i][j + 1])) removed.push(i++)
      else added.push(j++)
    }
    for (const index of removed) add('removed', before[index], oldSections[index])
    for (const index of added) add('added', after[index], newSections[index])
  }
  return result
}

export function changedLines(before: string, after: string): LineChange[] {
  if (before === after) return []
  const oldLines = before.split(/\r?\n/)
  const newLines = after.split(/\r?\n/)
  const oldSections = sections(oldLines)
  const newSections = sections(newLines)
  let start = 0
  while (start < oldLines.length && start < newLines.length && oldLines[start] === newLines[start]) start++
  let oldEnd = oldLines.length, newEnd = newLines.length
  while (oldEnd > start && newEnd > start && oldLines[oldEnd - 1] === newLines[newEnd - 1]) { oldEnd--; newEnd-- }
  return walkChanges(oldLines.slice(start, oldEnd), newLines.slice(start, newEnd), oldSections.slice(start, oldEnd), newSections.slice(start, newEnd))
}
