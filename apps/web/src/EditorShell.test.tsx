import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ViewTabs, extraTabs, orderedTabs } from './EditorShell'

const tabProps = {
  tab: 'Schematic', openTabs: ['Checks', 'Notes'], findingCount: 0, addOpen: false, inspectorOpen: false,
  onActivate: () => {}, onClose: () => {}, onAddOpen: () => {}, onInspector: () => {},
}

describe('project view tabs', () => {
  it('offers Notes after Checks, as a closable view', () => {
    expect(extraTabs).toEqual(['Components', 'Nets', 'BOM', 'Checks', 'Notes'])
    expect(orderedTabs(['Checks', 'Notes'])).toEqual(['Files', 'Schematic', 'PCB', '3D', 'Lab', 'Checks', 'Notes'])
  })

  it('renders the Notes tab with its icon and a count badge', () => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={3} />)
    expect(html).toContain('id="tab-Notes"')
    expect(html).toContain('d="M4 3h12v9l-5 5H4z M11 17v-5h5 M7 7h6 M7 10h3"')
    expect(html).toContain('<span class="badge" data-variant="count" data-status="neutral" aria-label="3 notes">3</span>')
  })

  it('uses the singular for one note and hides the badge without notes', () => {
    expect(renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={1} />)).toContain('aria-label="1 note">1</span>')
    expect(renderToStaticMarkup(<ViewTabs {...tabProps} noteCount={0} />)).not.toContain('aria-label="0 note')
  })

  it('offers Notes in Add view while it is closed', () => {
    const html = renderToStaticMarkup(<ViewTabs {...tabProps} openTabs={['Checks']} addOpen />)
    expect(html).not.toContain('id="tab-Notes"')
    expect(html).toContain('class="menu-item">Notes</button>')
  })
})
