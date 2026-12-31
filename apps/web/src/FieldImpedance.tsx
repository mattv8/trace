import { useEffect, useRef, useState } from 'react'
import type { ImpedanceAnswer } from './fieldApi'
import type { FieldImpedance as Segment } from './fieldData'
import type { KisiQuality } from './fieldKisi'
import { impedanceText } from './fieldPicture'
import { threeDigits } from './fieldTexts'
import type { FieldView } from './useFieldView'

interface Props { field: FieldView; net: string; canRun: boolean }

const ASK_AGAIN_MS = 1000
const isWaiting = ({ state }: ImpedanceAnswer) => state === 'waiting' || state === 'calculating'
const within = (percent: number) => `within ${threeDigits(percent)}\u00a0%`
const ohms = (value: number) => `${threeDigits(value)}\u00a0Ω`
const lengthOf = ({ from_mm: from, to_mm: to }: Segment) => Math.hypot(to[0] - from[0], to[1] - from[1])

export interface SegmentRow { layer: string; ohm: string; lengthMm: number; uncertainty: number }

/** Pieces of a layer with the same label on the board are one row, the longest first. */
export function segmentRows(segments: Segment[]): SegmentRow[] {
  const rows = new Map<string, SegmentRow>()
  for (const segment of segments) {
    const ohm = impedanceText(segment.ohm)
    const key = `${segment.layer} ${ohm}`
    const row = rows.get(key) ?? { layer: segment.layer, ohm, lengthMm: 0, uncertainty: 0 }
    rows.set(key, { ...row, lengthMm: row.lengthMm + lengthOf(segment), uncertainty: Math.max(row.uncertainty, segment.uncertainty_pct) })
  }
  return [...rows.values()].sort((a, b) => b.lengthMm - a.lengthMm)
}

/** Where the pieces come from and how good they are: as good as the least certain one. */
export function impedanceQuality(pieces: Segment[], fromKisi: KisiQuality | undefined): string {
  if (fromKisi === 'precise') return 'Calculated precisely'
  const uncertainty = Math.max(0, ...pieces.map(piece => piece.uncertainty_pct))
  return `${fromKisi ? 'Quick estimate' : 'Formula'}${uncertainty ? `, typically ${within(uncertainty)}` : ''}`
}

export function crosstalkNote([first]: ImpedanceAnswer['crosstalk']): string {
  return `Share of the other net's swing${first.edge_ps === undefined ? '' : ` for an edge of ${first.edge_ps}\u00a0ps`}. Slower edges couple less.`
}

export function useImpedance({ result, shown, impedance, impedanceRun }: Pick<FieldView, 'result' | 'shown' | 'impedance' | 'impedanceRun'>, net: string) {
  const key = `${result?.id} ${shown?.id} ${net}`
  const [known, setKnown] = useState<{ key: string; answer: ImpedanceAnswer | null; failed: string; asked: number }>({ key, answer: null, failed: '', asked: 0 })
  const current = known.key === key ? known : { key, answer: null, failed: '', asked: 0 }
  const shownKey = useRef(key)
  shownKey.current = key
  const waits = current.asked === 0 || (!!current.answer && !current.failed && isWaiting(current.answer))

  function follow(request: Promise<ImpedanceAnswer>, isWanted: () => boolean) {
    const settle = (change: { answer: ImpedanceAnswer } | { failed: string }) => {
      if (isWanted()) setKnown(before => ({ ...(before.key === key ? before : current), failed: '', ...change, asked: (before.key === key ? before.asked : 0) + 1 }))
    }
    request.then(answer => settle({ answer }), error => settle({ failed: error instanceof Error ? error.message : 'Request failed' }))
  }
  useEffect(() => {
    if (!waits) return
    let active = true
    const timer = setTimeout(() => follow(impedance(net), () => active), current.asked ? ASK_AGAIN_MS : 0)
    return () => { active = false; clearTimeout(timer) }
    // `asked` starts the next question after each answer.
  }, [impedance, net, key, waits, current.asked])
  return {
    answer: current.answer, failed: current.failed,
    calculatePrecisely: () => follow(impedanceRun(net), () => shownKey.current === key),
    retry: () => setKnown({ key, answer: null, failed: '', asked: 0 }),
  }
}

export function FieldImpedance({ field, net, canRun }: Props) {
  const { answer, failed, calculatePrecisely, retry } = useImpedance(field, net)
  const pieces = (field.shown?.data?.header.impedance ?? []).filter(piece => piece.net === net)
  return <section id="field-precise" className="field-impedance" aria-label={`Impedance of ${net}`}>
    {pieces.length > 0 && <>
      <p className="muted">{impedanceQuality(pieces, field.kisiNets[net])}</p>
      <ul aria-label="Trace">{segmentRows(pieces).map(({ layer, ohm, lengthMm }) => <li key={`${layer} ${ohm}`}>
        <span>{layer}, {threeDigits(lengthMm)}{'\u00a0'}mm</span><span className="num">{ohm}</span></li>)}</ul>
    </>}
    {!answer && !failed && <p className="muted">Loading pairs, crosstalk and vias…</p>}
    {failed && <p>Could not load pairs, crosstalk and vias: {failed} <button type="button" className="btn" data-variant="link" onClick={retry}>Try again</button></p>}
    {answer && <CouplingAndVias answer={answer} />}
    {answer && isWaiting(answer) && <p className="field-status"><span className="spinner" aria-hidden="true" />{answer.state === 'waiting' ? 'Waiting for the impedance calculation…' : 'Calculating precisely…'}</p>}
    {answer?.reason && <p>{answer.reason}</p>}
    {answer && !answer.precise && !isWaiting(answer) && answer.segments.length > 0 && <div className="field-buttons">
      <button type="button" className="btn" data-variant="secondary" disabled={!canRun} aria-describedby="field-precise-note" onClick={calculatePrecisely}>Calculate precisely</button>
      <span id="field-precise-note" className="muted">{canRun ? 'About a minute.' : 'Viewers cannot start it.'}</span>
    </div>}
  </section>
}

function CouplingAndVias({ answer }: { answer: ImpedanceAnswer }) {
  const { net, pairs, crosstalk, vias } = answer
  return <>
    {pairs.map(pair => <section key={pair.with} data-field-pair={pair.with}>
      <h4>Pair with <span className="mono">{pair.with}</span></h4>
      <ul>
        <li><span>Differential, {within(pair.uncertainty_pct)}</span><span className="num">{ohms(pair.differential_ohm)}</span></li>
        <li><span>Common</span><span className="num">{ohms(pair.common_ohm)}</span></li>
        <li><span>Coupled length</span><span className="num">{threeDigits(pair.coupled_mm)}{'\u00a0'}mm</span></li>
        {pair.skew_ps !== null && <li><span>Skew</span><span className="num">{threeDigits(pair.skew_ps)}{'\u00a0'}ps</span></li>}
      </ul>
    </section>)}
    {crosstalk.length > 0 && <section data-field-coupling="crosstalk">
      <h4>Crosstalk onto <span className="mono">{net}</span></h4>
      <table id="field-crosstalk-table" className="data-table num"><thead><tr><th scope="col">From</th><th scope="col">Near</th><th scope="col">Far</th></tr></thead>
        <tbody>{crosstalk.map(neighbour => <tr key={neighbour.net}>
          <td><span className="mono">{neighbour.net}</span><br /><span className="muted">{threeDigits(neighbour.parallel_mm)}{'\u00a0'}mm beside it, {threeDigits(neighbour.gap_mm)}{'\u00a0'}mm apart</span></td>
          <td>{threeDigits(neighbour.near_pct)}{'\u00a0'}%</td><td>{threeDigits(neighbour.far_pct)}{'\u00a0'}%</td></tr>)}</tbody></table>
      <p className="muted">{crosstalkNote(crosstalk)}</p>
    </section>}
    {vias.length > 0 && <section data-field-coupling="vias">
      <h4>Vias</h4>
      <ul>{viaRows(vias).map(({ text, count, ohm }) => <li key={text}><span>{text}{count > 1 && `, ${count} of them`}</span><span className="num">{ohms(ohm)}</span></li>)}</ul>
    </section>}
  </>
}

/** The answer names no place for a via, so vias that read the same are counted. */
export function viaRows(vias: ImpedanceAnswer['vias']): { text: string; count: number; ohm: number }[] {
  const rows = new Map<string, { text: string; count: number; ohm: number }>()
  for (const { from, to, drill_mm: drill, ohm, stub_mm: stub, uncertainty_pct: uncertainty } of vias) {
    const text = [`${from} to ${to}`, `${threeDigits(drill)}\u00a0mm drill`, stub > 0 && `${threeDigits(stub)}\u00a0mm stub`, within(uncertainty)].filter(Boolean).join(', ')
    const key = `${text} ${threeDigits(ohm)}`
    rows.set(key, { text, ohm, count: (rows.get(key)?.count ?? 0) + 1 })
  }
  return [...rows.values()]
}
