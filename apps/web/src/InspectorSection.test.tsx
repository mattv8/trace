import { expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { InspectorSection } from './InspectorSection'
import type { InspectorFolds } from './inspectorSections'

const folds = (open: boolean, setOpen: InspectorFolds['setOpen'] = () => {}): InspectorFolds => ({ isOpen: () => open, setOpen })

it('shows a folded value and an always visible mark', () => {
  const html = renderToStaticMarkup(<InspectorSection id="inspector-simulation" name="simulation" folds={folds(false)} title="Simulation" value="Run" mark="1 fail">Body</InspectorSection>)
  expect(html).toContain('Run')
  expect(html).toContain('1 fail')
})

it('hides the folded value while the section is open', () => {
  const html = renderToStaticMarkup(<InspectorSection id="inspector-simulation" name="simulation" folds={folds(true)} title="Simulation" value="Run">Body</InspectorSection>)
  expect(html).not.toContain('Run')
  expect(html).toContain('data-inspector-section="simulation"')
})

it('records only toggles that differ from the requested state', () => {
  const setOpen = vi.fn()
  const element = InspectorSection({ id: 'inspector-simulation', name: 'simulation', title: 'Simulation', folds: folds(true, setOpen), children: 'Body' })
  element.props.onToggle({ currentTarget: { open: true } })
  expect(setOpen).not.toHaveBeenCalled()
  element.props.onToggle({ currentTarget: { open: false } })
  expect(setOpen).toHaveBeenCalledWith('simulation', false)
})
