import { PageShell } from './accounts/shared'
import { SystemNotes } from './SystemNotes.tsx'
import type { SystemNotesApi } from './systemNotes'
import type { RefObject } from 'react'

export function SystemNotesPage({ api, isOpen, hasAccounts, onClose, escapeRef }: { api: SystemNotesApi; isOpen: boolean; hasAccounts: boolean; onClose: () => void; escapeRef: RefObject<() => boolean> }) {
  return <PageShell id="system-notes-page" title="System notes" onClose={onClose}><SystemNotes api={api} isOpen={isOpen} personal={hasAccounts} escapeRef={escapeRef} /></PageShell>
}
