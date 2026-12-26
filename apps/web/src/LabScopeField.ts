import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FieldChannel, FieldSamples } from './fieldApi'
import type { FieldClock } from './fieldClock'
import type { LabReport } from './lab'
import { differenceOf, magnitudes, type SampledRecord } from './labChannels'
import type { ScopeWindow } from './scopeMath'
import type { FieldView } from './useFieldView'

/** Pending: not here yet. Failed: may work on a second try. Missing: the fields have no value for it. */
export type RecordState = { status: 'pending' | 'failed' | 'missing' } | { status: 'ready'; record: SampledRecord }

const PENDING: RecordState = { status: 'pending' }
const SAME_AXIS = 1e-9
export const isFieldPoint = (trace: string) => /^[be]:/.test(trace)

/** The same clock, counted in another unit: with 1000 a clock in s reads and takes ms. */
export function clockInUnit(clock: FieldClock, perUnit: number): FieldClock {
  if (perUnit === 1) return clock
  return { ...clock, get: () => ({ ...clock.get(), value: clock.get().value * perUnit }), set: value => clock.set(value / perUnit) }
}

/** Whether the fields belong to this report. For a moment after a run they are still those of the one before. */
export function isFieldOf(field: Pick<FieldView, 'result'>, report: Pick<LabReport, 'revision'>, [from, to]: ScopeWindow, perUnit: number): boolean {
  const { result } = field
  if (!result?.axis || result.revision !== report.revision) return false
  const ends = [result.axis.from * perUnit, result.axis.to * perUnit].sort((a, b) => a - b)
  const isNear = (a: number, b: number) => Math.abs(a - b) <= SAME_AXIS * Math.max(Math.abs(from), Math.abs(to))
  return isNear(ends[0], from) && isNear(ends[1], to)
}

/** A loaded trace as the scope draws it: in the unit of its axis, never falling, and for ac the magnitude. */
export function scopeRecord({ x, values, imaginary }: FieldSamples, perUnit: number): SampledRecord {
  const axis = perUnit === 1 ? x : x.map(value => value * perUnit)
  const isFalling = axis[0] > axis[axis.length - 1]
  // slice, because the loaded samples are shared with the time control.
  const rising = <T extends Float32Array | Float64Array>(list: T) => isFalling ? list.slice().reverse() : list
  if (!imaginary) return { x: rising(axis), values: rising(values) }
  const parts = { real: rising(values), imaginary: rising(imaginary) }
  return { x: rising(axis), values: magnitudes(parts.real, parts.imaginary), parts }
}

/** Counts how often a value was replaced by another one. */
function useVersion(value: unknown): number {
  const known = useRef({ value, count: 0 })
  if (known.current.value !== value) known.current = { value, count: known.current.count + 1 }
  return known.current.count
}

/** The full records of these channels. One that fails leaves the others alone. */
export function useFieldRecords(field: FieldView | undefined, channels: FieldChannel[], perUnit: number) {
  const trace = field?.trace, data = field?.shown?.data
  const result = field?.result?.id ?? ''
  const isDataComing = !!field && !field.dataFailed && ['waiting', 'recording', 'calculating', 'ready'].includes(field.state ?? 'waiting')
  const [states, setStates] = useState<ReadonlyMap<string, RecordState>>(new Map())
  const asked = useRef(new Set<string>())
  // The field at a point comes from the data set. A pad has another record once `trace` is another function.
  const dataVersion = useVersion(data), recordVersion = useVersion(trace)
  const keyOf = useCallback((id: string) => `${result} ${id} ${isFieldPoint(id) ? dataVersion : recordVersion}`, [result, dataVersion, recordVersion])
  const wanted = channels.map(channel => channel.trace).filter(id => !differenceOf(id)).join(' ')

  const load = useCallback((id: string) => {
    if (!trace) return
    const key = keyOf(id)
    const settle = (state: RecordState) => { if (asked.current.has(key)) setStates(previous => new Map(previous).set(key, state)) }
    asked.current.add(key)
    trace(id).then(
      samples => settle({ status: 'ready', record: scopeRecord(samples, perUnit) }),
      () => settle({ status: isFieldPoint(id) ? 'missing' : 'failed' }),
    )
  }, [trace, keyOf, perUnit])

  useEffect(() => {
    asked.current.clear()
    setStates(new Map())
  }, [result])
  useEffect(() => {
    if (!result || !wanted) return
    for (const id of wanted.split(' ')) if (!asked.current.has(keyOf(id)) && (data || !isFieldPoint(id))) load(id)
  }, [result, wanted, data, keyOf, load])

  return useMemo(() => ({
    stateOf: (id: string): RecordState => states.get(keyOf(id)) ?? (isFieldPoint(id) && !data && !isDataComing ? { status: 'missing' } : PENDING),
    retry: (id: string) => {
      setStates(previous => new Map(previous).set(keyOf(id), PENDING))
      load(id)
    },
  }), [states, keyOf, load, data, isDataComing])
}
