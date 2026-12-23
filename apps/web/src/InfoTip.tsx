import type { ReactNode } from 'react'
import { Icon } from './EditorShell'

export function InfoTip({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return <>
    <button type="button" className="icon-btn" popoverTarget={id} aria-label={label} title={label} data-info-tip-button><Icon name="Info" /></button>
    <div id={id} popover="auto" role="note" aria-label={label} className="popover info-tip" data-info-tip>{children}</div>
  </>
}
