import { describe, expect, it } from 'vitest'
import { changedLines } from './lineChanges'

describe('changedLines', () => {
  it('ignores blank lines and strips list markers and headings', () => {
    expect(changedLines('', '- diode\n* relay\n1. resistor\n2) meter\n\n## Tools')).toEqual([
      { kind: 'added', text: 'diode', section: null },
      { kind: 'added', text: 'relay', section: null },
      { kind: 'added', text: 'resistor', section: null },
      { kind: 'added', text: 'meter', section: null },
      { kind: 'added', text: 'Tools', section: 'Tools' },
    ])
  })
  it('recognizes only headings that the renderer recognizes', () => {
    expect(changedLines('', ' # Indented\n##  Two spaces\n# Heading\n- part')).toEqual([
      { kind: 'added', text: '# Indented', section: null },
      { kind: 'added', text: '##  Two spaces', section: null },
      { kind: 'added', text: 'Heading', section: 'Heading' },
      { kind: 'added', text: 'part', section: 'Heading' },
    ])
  })
  it('keeps unchanged lines out and orders removals before additions at each place', () => {
    expect(changedLines('a\nsame\nb', 'x\nsame\ny')).toEqual([
      { kind: 'removed', text: 'a', section: null }, { kind: 'added', text: 'x', section: null },
      { kind: 'removed', text: 'b', section: null }, { kind: 'added', text: 'y', section: null },
    ])
    expect(changedLines('same', 'same')).toEqual([])
    expect(changedLines('same\nold', 'same\nnew')).toEqual([
      { kind: 'removed', text: 'old', section: null }, { kind: 'added', text: 'new', section: null },
    ])
  })
  it('reports changes in their own sections, with readable lines', () => {
    expect(changedLines('## Parts\n- Diode\n\n## Tools\n* Meter', '## Parts\n- Resistor\n\n## Tools\n* Meter')).toEqual([
      { kind: 'removed', text: 'Diode', section: 'Parts' },
      { kind: 'added', text: 'Resistor', section: 'Parts' },
    ])
  })
  it('bounds work for large unrelated texts', () => {
    const result = changedLines('a\n'.repeat(16000), 'b\n'.repeat(16000))
    expect(result).toHaveLength(32000)
  })
})
