import type { FieldSummary, ImpedanceAnswer } from './fieldApi'
import type { FieldImpedance, FieldPlace } from './fieldData'

/** How the pieces of a net were calculated when they do not come from the data set. */
export type KisiQuality = 'quick' | 'precise'

/** kisi's pieces for the nets that were asked for, of one result calculated with one stack. */
export interface KisiPieces {
  key: string
  nets: Record<string, { quality: KisiQuality; pieces: FieldImpedance[] }>
}

interface WithImpedance { impedance: FieldImpedance[]; places: FieldPlace[] }

const OLDER_NUMBER = 'From the formula, before the precise calculation.'

/** What the answers belong to. Null while no finished calculation is known. */
export function kisiKey(project: string, result: string | null, summary: Pick<FieldSummary, 'stack'> | null): string | null {
  return result && summary ? JSON.stringify([project, result, summary.stack]) : null
}

export function remembered(known: KisiPieces | null, key: string, { net, precise, segments }: ImpedanceAnswer): KisiPieces | null {
  const nets = known?.key === key ? known.nets : {}
  if (!segments.length || (nets[net]?.quality === 'precise' && !precise)) return known
  return { key, nets: { ...nets, [net]: { quality: precise ? 'precise' : 'quick', pieces: segments } } }
}

/** The nets whose pieces come from kisi: those with a precise answer, and those the data set has no pieces for. */
export function kisiNets(own: FieldImpedance[], known: KisiPieces | null, key: string | null): Record<string, KisiQuality> {
  if (!known || known.key !== key) return {}
  return Object.fromEntries(Object.entries(known.nets)
    .filter(([net, { quality }]) => quality === 'precise' || !own.some(piece => piece.net === net))
    .map(([net, { quality }]) => [net, quality]))
}

/** The same header with kisi's pieces in place of its own, so that every view shows one impedance per piece. */
export function withKisi<T extends WithImpedance>(own: T, known: KisiPieces | null, key: string | null): T {
  const nets = kisiNets(own.impedance, known, key)
  if (!Object.keys(nets).length) return own
  return {
    ...own,
    impedance: [...own.impedance.filter(piece => !nets[piece.net]), ...Object.keys(nets).flatMap(net => known!.nets[net].pieces)],
    places: own.places.map(place => place.kind === 'impedance' && nets[place.net] ? withOrigin(place) : place),
  }
}

const withOrigin = (place: FieldPlace): FieldPlace => ({
  ...place,
  detail: place.detail ? `${place.detail.replace(/\.$/, '')}. ${OLDER_NUMBER}` : OLDER_NUMBER,
  text: `${place.text} ${OLDER_NUMBER}`,
})
