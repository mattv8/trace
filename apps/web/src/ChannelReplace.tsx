import { useId } from 'react'
import type { FieldChannel } from './fieldApi'
import './ChannelReplace.css'

/** Which of the four channels gives way to a new one. */
export function ChannelReplace({ channels, onChoose }: { channels: FieldChannel[]; onChoose: (number: FieldChannel['number']) => void }) {
  const heading = useId()
  return <div className="channel-replace" data-channel-replace>
    <p id={heading}>All four channels are in use. Replace:</p>
    <div role="group" aria-labelledby={heading}>{channels.map(({ number, label }) =>
      <button key={number} type="button" className="list-row" aria-label={`Replace channel ${number}, ${label}`} onClick={() => onChoose(number)}>
        <b style={{ color: `var(--scope-${number})` }}>{number}</b><span>{label}</span></button>)}</div>
  </div>
}
