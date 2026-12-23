import type { ReactNode } from 'react'
import { Icon } from './EditorShell'

export function InfoTipButton({ id, label }: { id: string; label: string }) {
  return <button type="button" className="icon-btn" popoverTarget={id} aria-label={label} title={label} data-info-tip-button><Icon name="Info" /></button>
}

export function InfoTipNote({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return <div id={id} popover="auto" role="note" aria-label={label} className="popover info-tip" data-info-tip>{children}</div>
}

export function InfoTip({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return <>
    <InfoTipButton id={id} label={label} />
    <InfoTipNote id={id} label={label}>{children}</InfoTipNote>
  </>
}
