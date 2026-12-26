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

export function ValueHere({ field, trace, heightMm }: Props) {
  const { clock, result, peak, trace: load } = field
  const data = field.shown?.data ?? null
  const [record, setRecord] = useState<SampledRecord | null>(null)
  useEffect(() => {
    if (!trace) return
    let active = true
    load(trace).then(samples => { if (active) setRecord(scopeRecord(samples, 1)) }, () => { /* The buttons below say what is not known. */ })
    return () => { active = false }
  }, [load, trace])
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
