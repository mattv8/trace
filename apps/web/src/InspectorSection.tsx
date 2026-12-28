import type { ReactNode } from 'react'
import { Icon } from './EditorShell'
import type { InspectorFolds, InspectorSectionName } from './inspectorSections'
import './InspectorSection.css'

/** The content of one independent inspector fold; whether it is open comes from `folds`. */
export interface InspectorSectionProps {
  id: string
  name: InspectorSectionName
  folds: InspectorFolds
  title: ReactNode
  /** Shown only while the section is folded. */
  value?: ReactNode
  /** Always shown, such as a count. */
  mark?: ReactNode
  action?: ReactNode
  children: ReactNode
}

/** A native fold that records only changes made by the person. */
export function InspectorSection({ id, name, folds, title, value, mark, action, children }: InspectorSectionProps) {
  const open = folds.isOpen(name)
  return <details id={id} className="inspector-accordion" data-inspector-section={name} open={open} onToggle={event => {
    // Programmatic open changes also fire toggle; only record a change from the requested state.
    if (event.currentTarget.open !== open) folds.setOpen(name, event.currentTarget.open)
  }}>
    <summary className="details-heading">
      <h2>{title}</h2>
      {!open && value && <span className="inspector-section-value">{value}</span>}
      {mark && <span className="inspector-section-mark">{mark}</span>}
      {action && <span className="inspector-section-action">{action}</span>}
      <span className="inspector-section-chevron"><Icon name="Chevron" /></span>
    </summary>
    <div className="details-body">{children}</div>
  </details>
}

export function CountMark({ count }: { count: number }) {
  return <span className="badge" data-status="neutral" data-variant="count">{count}</span>
}
