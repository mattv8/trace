import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { testView } from './fieldTestView'
import { testLayout } from './layoutTestView'
import { ModelPanel } from './ModelPanel'
import type { FieldView } from './useFieldView'

const panel = (field: FieldView, tab: 'PCB' | '3D' = '3D') => renderToStaticMarkup(<ModelPanel field={field} tab={tab} view={testLayout()} states={{}} onRetry={() => {}} />)
const attributes = (markup: string, name: string) => [...markup.matchAll(new RegExp(`${name}="([^"]+)"`, 'g'))].map(match => match[1])

describe('the drawer of 3D View', () => {
  it('has Copper and KiCad model while results are on', () => {
    const markup = panel(testView())
    expect(attributes(markup, 'data-layer-group')).toEqual(['copper', 'model'])
    expect(attributes(markup, 'data-layer')).toEqual(['F.Cu', 'In1.Cu', 'B.Cu'])
    expect(attributes(markup, 'data-model-layer')).toEqual(['board', 'components'])
  })
  it('is empty while results are off, and on Layout', () => {
    expect(panel(testView({ shownIn: () => false }))).toBe('')
    expect(panel(testView(), 'PCB')).toBe('')
  })
})
