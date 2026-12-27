import { PageShell } from './accounts/shared'
import { SystemNotes } from './SystemNotes.tsx'
import type { SystemNotesApi } from './systemNotes'
import type { RefObject } from 'react'

export function Settings({ api, isOpen, hasAccounts, onClose, escapeRef }: { api: SystemNotesApi; isOpen: boolean; hasAccounts: boolean; onClose: () => void; escapeRef: RefObject<() => boolean> }) {
  return <PageShell id="settings-panel" title="Settings" onClose={onClose}><SystemNotes api={api} isOpen={isOpen} personal={hasAccounts} escapeRef={escapeRef} /></PageShell>
}
