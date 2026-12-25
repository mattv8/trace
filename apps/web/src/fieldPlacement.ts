import type { FieldOptions, FieldPin } from './fieldApi'
import type { FieldConnection } from './fieldData'

export interface ConnectionRow extends FieldConnection { canChange: boolean }

const CHOSEN: Record<FieldConnection['chosen'], string> = {
  bench: 'set by the bench', copper: 'set by the copper model', only: 'the only pad that fits', automatic: 'chosen automatically', override: 'chosen by you',
}

export const pinName = (pin: FieldPin): string => pin.join('.')
export const padNames = ({ pads }: Pick<FieldConnection, 'pads'>): string => pads.map(pinName).join(', ')
export const shortChosenText = ({ chosen }: Pick<FieldConnection, 'chosen'>): string => CHOSEN[chosen]

const hasChoice = ({ candidates }: FieldConnection) => candidates.length > 1

/** A contact of several pads goes by its part: "J3" and not one of its pads. */
export function placeName(pin: FieldPin, { pads }: Pick<FieldConnection, 'pads'>): string {
  const isOneContact = pads.length > 1 && pads.every(([ref]) => ref === pin[0])
  return isOneContact ? pin[0] : pinName(pin)
}

const MOST_NAMED_PLACES = 4

export function chosenText(connection: FieldConnection): string {
  const { chosen, candidates } = connection
  if (chosen !== 'automatic' || !hasChoice(connection)) return shortChosenText(connection)
  const names = candidates.map(pin => placeName(pin, connection))
  const named = names.length > MOST_NAMED_PLACES ? '' : `: ${names.slice(0, -1).join(', ')} or ${names.at(-1)}`
  return `${shortChosenText(connection)}, ${names.length} places possible${named}`
}

/** "source:supply" is the bench source supply. A bare number only counts the loads and is no name. */
export function connectionName({ id }: Pick<FieldConnection, 'id'>): string {
  const [kind, ...parts] = id.split(':')
  if (!parts.length) return kind[0].toUpperCase() + kind.slice(1)
  return parts.filter(part => !/^\d+$/.test(part)).join(' ')
}

export function connectionSummary(connections: FieldConnection[]): string {
  const automatic = connections.filter(({ chosen }) => chosen === 'automatic')
  const open = automatic.filter(hasChoice).length
  const detail = open ? `, ${open} with several possible pads` : automatic.length ? `, ${automatic.length} automatic` : ''
  return `Connections: ${connections.length}${detail}`
}

/** One way in, one way out, or one of both read as a sentence. */
export function sentenceEnds(connections: FieldConnection[]): { enters?: FieldConnection; leaves?: FieldConnection } | null {
  const [leaves, ...otherLoads] = connections.filter(({ kind }) => kind === 'load')
  const [enters, ...otherSources] = connections.filter(({ kind }) => kind !== 'load')
  return (enters || leaves) && !otherLoads.length && !otherSources.length ? { enters, leaves } : null
}

/** `placement` holds the choices asked for, which the connections of an earlier calculation do not show yet. */
export function connectionRows(connections: FieldConnection[], placement: FieldOptions['placement']): ConnectionRow[] {
  return connections.map(connection => {
    const asked = placement?.[connection.id]
    const chosen = asked ? 'override' as const : placement && connection.chosen === 'override' ? 'automatic' as const : connection.chosen
    const shown = { ...connection, chosen, pads: asked ? [asked] : connection.pads }
    return { ...shown, canChange: hasChoice(shown) && (chosen === 'automatic' || chosen === 'override') }
  }).sort((a, b) => Number(b.canChange) - Number(a.canChange))
}

/** What to post for a new pad, or for the automatic one when `pin` is null. The project remembers it. */
export function placementChange(options: FieldOptions | null, id: string, pin: FieldPin | null): FieldOptions {
  const { [id]: _replaced, ...others } = options?.placement ?? {}
  return { placement: pin ? { ...others, [id]: pin } : others, remember: ['placement'] }
}
