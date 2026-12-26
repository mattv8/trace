import { useEffect, useState } from 'react'
import { timeParts } from './fieldTime'
import { heightText, peakRange, type FieldInstant } from './fieldPicture'
import { coveredEnd } from './fieldData'
import { formatSi, SI_UNITS } from './labScope'
import { ClockText } from './LabScopeChart.tsx'
import { scopeRecord } from './LabScopeField'
import type { SampledRecord } from './labChannels'
import { valueAt } from './scopeMath'
import type { FieldView } from './useFieldView'
import { threeDigits } from './fieldTexts'
import { channelFor } from './useFieldView'

type Props = {
  field: FieldView
  trace: string | null
  /** Of a field picture, or null for a pad. */
  heightMm: number | null
}

const valueText = (value: number, unit: string) => SI_UNITS.includes(unit) ? formatSi(threeDigits(value), unit) : `${threeDigits(value)}\u00a0${unit}`

interface PeakSpan { text: string; end: number }

/** What a place shows at the moment of the clock, or its highest value while the peak is shown. */
export function valueHere({ x, values }: SampledRecord, unit: string, moment: { instant: FieldInstant; text: string } | PeakSpan): string {
  if ('end' in moment) {
    const highest = Array.from(values).reduce((most, value, index) => x[index] <= moment.end && Math.abs(value) > Math.abs(most) ? value : most, 0)
    return `${valueText(highest, unit)} at most ${moment.text}`
  }
  const value = valueAt(x, values, moment.instant.value)
  return value === null ? '' : `${valueText(value, unit)} at ${moment.text}`
}

/** The record of a trace in the fields on display, or null until it is there. */
export function useRecordHere({ trace: load, shown }: Pick<FieldView, 'trace' | 'shown'>, trace: string | null): SampledRecord | null {
  const key = `${shown?.id} ${trace}`
  const [loaded, setLoaded] = useState<{ key: string; load: FieldView['trace']; record: SampledRecord } | null>(null)
  useEffect(() => {
    if (!trace) return
    let active = true
    load(trace).then(samples => { if (active) setLoaded({ key, load, record: scopeRecord(samples, 1) }) }, () => { /* The buttons below say what is not known. */ })
    return () => { active = false }
  }, [load, trace, key])
  return loaded?.key === key && loaded.load === load ? loaded.record : null
}

export function ValueHere({ field, trace, heightMm }: Props) {
  const { clock, result, peak } = field
  const data = field.shown?.data ?? null
  const record = useRecordHere(field, trace)
  if (!trace || !record || !result?.axis) return null
  const range = { analysis: data?.header.analysis ?? 'tran', ...result.axis } as const
  const { unit } = channelFor(1, trace, field.traces, [])
  const read = () => {
    const instant = clock.get()
    const span = { text: peakRange(data), end: (data && coveredEnd(data)) ?? Infinity }
    // Records of a sweep hold amplitudes, whatever the phase of the picture.
    const text = range.analysis === 'ac' ? `${formatSi(instant.value, range.unit)}, amplitude` : timeParts(range, instant).now
    return valueHere(record, unit, peak ? span : { instant, text })
  }
  return <p className="num" data-value-here={trace}><ClockText clock={clock} read={read} />{heightMm !== null && `, ${heightText(heightMm)}`}</p>
}
