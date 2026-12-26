import { useEffect, useMemo, useState } from 'react'
import { fieldPicture, isPeakReady, needsPreparation, preparePeak, preparePicture, type FieldPicture } from './fieldPicture'
import type { ShownFields } from './fieldSession'
import type { FieldView } from './useFieldView'

export type PictureChoice = Pick<FieldView, 'place' | 'quantity'> & { shown: Pick<ShownFields, 'data'> | null }

/** The net a picture is about: the selected one, else that of the chosen place, else the first with a return path. Impedance compares all nets until one is selected. */
export function pictureNet({ shown, place, quantity }: PictureChoice, selectedNet: string): string {
  const data = shown?.data
  if (selectedNet || !data || quantity === 'impedance') return selectedNet
  const { places, nets } = data.header
  const hasReturn = (net: string | undefined) => !!net && !!nets[net]?.return
  const chosen = places.find(item => item.id === place)?.net
  if (hasReturn(chosen)) return chosen!
  return places.find(item => hasReturn(item.net))?.net ?? ''
}

type PictureSettings = PictureChoice & Pick<FieldView, 'sliceMm' | 'scale' | 'peak'>
const nothing: PictureSettings = { shown: null, quantity: 'voltage-drop', sliceMm: 0, scale: 'auto', peak: false, place: null }

/** What the chosen result shows, ready to draw. Null while there is no data or its scale is still being searched. */
export function useFieldPicture(view: PictureSettings | null | undefined, selectedNet: string): FieldPicture | null {
  const field = view ?? nothing
  const { quantity, sliceMm, scale, peak } = field
  const data = field.shown?.data ?? null
  const net = pictureNet(field, selectedNet)
  const request = useMemo(() => ({ quantity, net: net || null, heightMm: sliceMm, scale }), [quantity, net, sliceMm, scale])
  const [prepared, setPrepared] = useState<unknown>(null)
  const isReady = useMemo(() => !!data && (prepared === request || !needsPreparation(data, request)), [data, request, prepared])
  const picture = useMemo(() => data && isReady ? fieldPicture(data, request) : null, [data, request, isReady])
  const [preparedPeak, setPreparedPeak] = useState<FieldPicture | null>(null)

  useEffect(() => {
    if (!data || isReady) return
    const stop = new AbortController()
    preparePicture(data, request, stop.signal).then(() => setPrepared(request), () => { /* Another picture was asked for. */ })
    return () => stop.abort()
  }, [data, request, isReady])
  useEffect(() => {
    if (!picture || !peak || isPeakReady(picture)) return
    const stop = new AbortController()
    preparePeak(picture, stop.signal).then(() => setPreparedPeak(picture), () => { /* Another picture was asked for. */ })
    return () => stop.abort()
  }, [picture, peak])
  return picture && peak && preparedPeak !== picture && !isPeakReady(picture) ? null : picture
}
