import type { HarnessClientId } from './onboarding'
import { agentIcons } from './agentIcons'
import './AgentStrip.css'

export interface AgentStripProps {
  clients: readonly { id: HarnessClientId; label: string }[]
  selected: HarnessClientId | null
  guideId: string
  onToggle: () => void
  onSelect: (id: HarnessClientId) => void
}

export function AgentStrip({ clients, selected, guideId, onToggle, onSelect }: AgentStripProps) {
  return (
    <section id="onboarding-strip" aria-label="Connect your agent">
      <button type="button" className="btn agent-strip-label" data-variant="ghost" onClick={onToggle}
        aria-expanded={selected !== null} aria-controls={selected !== null ? guideId : undefined}>
        Connect your agent to build
      </button>
      <div id="onboarding-clients" role="group" aria-label="Agent">
        {clients.map(client => {
          const Icon = agentIcons[client.id]
          return (
            <button key={client.id} type="button" className="icon-btn" data-client={client.id}
              aria-pressed={selected === client.id} title={`Set up ${client.label}`}
              aria-label={`Set up ${client.label}`} onClick={() => onSelect(client.id)}>
              <Icon />
            </button>
          )
        })}
      </div>
    </section>
  )
}
