import { useCallback, useEffect, useMemo, useState } from 'react'
import type { Component } from './types'

export function missingNetNote(net: string): string {
  return `${net} is not in the design shown.`
}

export function hasNet(components: Pick<Component, 'pins'>[], net: string): boolean {
  return components.some(({ pins }) => Object.values(pins ?? {}).includes(net))
}

/** Selects a net that was clicked on a result. An older result can have nets that the design shown does not know; then a note says so until the next click. */
export function useNetChoice({ components, onNet, scope }: { components: Component[]; onNet: (net: string) => void; /** The note goes when this changes. */ scope: unknown }) {
  const [missing, setMissing] = useState('')
  const clearNote = useCallback(() => setMissing(''), [])
  useEffect(clearNote, [clearNote, scope])
  const chooseNet = useCallback((net: string) => { if (hasNet(components, net)) onNet(net); else setMissing(net) }, [components, onNet])
  return useMemo(() => ({ chooseNet, clearNote, note: missing && missingNetNote(missing) }), [chooseNet, clearNote, missing])
}
