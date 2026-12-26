import { useEffect, useMemo, useState } from 'react'
import { fieldPicture, isPeakReady, needsPreparation, preparePeak, preparePicture, type FieldPicture } from './fieldPicture'
import type { FieldData } from './fieldData'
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

export type PictureSettings = PictureChoice & Pick<FieldView, 'sliceMm' | 'scale' | 'peak'>
const nothing: PictureSettings = { shown: null, quantity: 'voltage-drop', sliceMm: 0, scale: 'auto', peak: false, place: null }

/** What the person looks at. */
export type ShownPicture = Omit<PictureSettings, 'shown'> & { selectedNet: string }

/** Prepares the picture of `data` that is looked at, and again if that changes meanwhile, so that it can be drawn at once. */
export async function prepareShown(data: FieldData, shownNow: () => ShownPicture): Promise<void> {
  for (let shown = shownNow(), before = ''; before !== JSON.stringify(shown); shown = shownNow()) {
    before = JSON.stringify(shown)
    await prepare(data, shown)
  }
}

async function prepare(data: FieldData, { quantity, sliceMm, scale, peak, place, selectedNet }: ShownPicture): Promise<void> {
  const net = pictureNet({ shown: { data }, quantity, place }, selectedNet)
  const request = { quantity, net: net || null, heightMm: sliceMm, scale }
  await preparePicture(data, request)
  if (peak) await preparePeak(fieldPicture(data, request))
}

/** What the chosen result shows, ready to draw. Null while there is no data or its scale is still being searched. */
export function useFieldPicture(view: PictureSettings | null | undefined, selectedNet: string): FieldPicture | null {
  const field = view ?? nothing
  const { quantity, sliceMm, scale, peak } = field
  const data = field.shown?.data ?? null
  const net = pictureNet(field, selectedNet)
  const request = useMemo(() => ({ quantity, net: net || null, heightMm: sliceMm, scale }), [quantity, net, sliceMm, scale])
  const [prepared, setPrepared] = useState<{ data: FieldData; request: unknown } | null>(null)
  const isReady = useMemo(() => !!data && ((prepared?.data === data && prepared.request === request) || !needsPreparation(data, request)), [data, request, prepared])
  const picture = useMemo(() => data && isReady ? fieldPicture(data, request) : null, [data, request, isReady])
  const [preparedPeak, setPreparedPeak] = useState<FieldPicture | null>(null)

  useEffect(() => {
    if (!data || isReady) return
    const stop = new AbortController()
    preparePicture(data, request, stop.signal).then(() => setPrepared({ data, request }), () => { /* Another picture was asked for. */ })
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
