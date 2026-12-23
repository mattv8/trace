import { useEffect } from 'react'
import { request } from '../accountApi'
import { PageShell, Panel, useAction } from './shared'

export function ArchivedPanel({ name, onClose, onRestored }: { name: string; onClose: () => void; onRestored: (name: string) => void }) {
  const action = useAction()
  useEffect(() => { document.getElementById('share-archived-state-title')?.focus() }, [])
  async function restore() {
    if (await action.run(() => request(`/api/projects/${encodeURIComponent(name)}/unarchive`, 'POST', {}))) onRestored(name)
  }
  return <PageShell id="share-archived-state" title={`${name} is archived`} onClose={onClose}>
    <Panel id="share-archived-details" title="Hidden from everyone" description="Files and history are kept. You can also restore it later from Account." error={action.error} onDismissError={() => action.setError(null)} action={<button type="button" className="btn" data-variant="secondary" disabled={action.busy} onClick={() => void restore()}>Restore</button>}>
      {null}
    </Panel>
  </PageShell>
}
