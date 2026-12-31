import { useId } from 'react'
import { fieldQuantities, type FieldSummary } from './fieldApi'
import { fieldHeights, fieldResults, heightName } from './fieldPicture'
import { availableQuantities } from './useFieldView'
import type { FieldDisplay, FieldQuantity, FieldScale, FieldView } from './useFieldView'
import './Visualization.css'

type Tab = 'PCB' | '3D'
const NOT_IN_RESULT = 'Not in this result.'
const NOT_CALCULATED_MEMORY = 'Not calculated: not enough memory.'
export const FIELD_MARKS = [['flow', 'Current flow'], ['places', 'Places'], ['probes', 'Probes']] as const
const SCALES: readonly FieldScale[] = ['auto', 'linear', 'log']
const SCALE_NAMES: Record<FieldScale, string> = { auto: 'Auto', linear: 'Linear', log: 'Log' }

/** Names the picture drawn in this tab, or says that it is off. */
export function visualizationValue(field: FieldView, tab: Tab): string {
  return field.shownIn(tab) ? fieldResults[field.quantity].name : 'Off'
}

/** Why a quantity is missing: memory is the reason where it left out the electric stress. */
function missingText(quantity: FieldQuantity, summary: FieldSummary | null): string {
  const omitted = summary?.limits.availability?.electric_field
  return quantity === 'electric-stress' && omitted?.state === 'omitted' && omitted.reason === 'memory' ? NOT_CALCULATED_MEMORY : NOT_IN_RESULT
}

function Quantity({ field, tab, quantity, available }: { field: FieldView; tab: Tab; quantity: FieldQuantity; available: boolean }) {
  const reason = useId()
  return <label className="visualization-quantity" data-field-layer={quantity}>
    <input type="radio" name="field-result" checked={field.quantity === quantity} disabled={!available} aria-describedby={available ? undefined : reason} onChange={() => { field.setQuantity(quantity); field.setShownIn(tab, true) }} />
    <span>{fieldResults[quantity].name}{!available && <small id={reason}>{missingText(quantity, field.shown?.summary ?? null)}</small>}</span>
  </label>
}

/** Controls the result picture and the marks drawn with it. */
export function Visualization({ field, tab, hasKicad }: { field: FieldView; tab: Tab; hasKicad: boolean }) {
  const shown = field.shownIn(tab)
  const data = field.shown?.data
  const available = data ? availableQuantities(data) : fieldQuantities
  const key: keyof FieldDisplay = tab === 'PCB' ? 'kicadOpacity' : 'modelOpacity'
  const hasSlice = field.quantity === 'magnetic-field' || field.quantity === 'electric-stress'
  const heights = data && hasSlice ? fieldHeights(data, field.quantity).filter(height => tab === '3D' || (field.sliceMm < 0 ? height < 0 : height >= 0)) : []
  const slice = heights.reduce((best, height, index) => Math.abs(height - field.sliceMm) < Math.abs(heights[best] - field.sliceMm) ? index : best, 0)
  const opacity = Math.round(field.display[key] * 100)
  return <div className="visualization">
    <label className="visualization-check"><input id="visualization-shown" type="checkbox" checked={shown} onChange={event => field.setShownIn(tab, event.target.checked)} /> Show on board</label>
    <div className="visualization-quantities" data-shown={shown || undefined} role="radiogroup" aria-label="Visualization">
      {fieldQuantities.map(quantity => <Quantity key={quantity} field={field} tab={tab} quantity={quantity} available={available.includes(quantity)} />)}
    </div>
    <div className="visualization-marks">{FIELD_MARKS.map(([name, label]) => <label key={name} className="visualization-check" data-field-layer={name}>
      <input type="checkbox" aria-label={`Show ${label}`} checked={field.display[name]} disabled={!shown} onChange={event => field.setDisplay({ [name]: event.target.checked })} /> {label}
    </label>)}</div>
    {shown && <div className="visualization-settings">
      {hasKicad && <label className="visualization-setting"><span>{tab === 'PCB' ? 'KiCad layers' : 'KiCad model'}</span>
        <input id="field-opacity" className="visualization-range" type="range" min={0} max={100} step={5} value={opacity} aria-valuetext={`${opacity} %`} onChange={event => field.setDisplay({ [key]: Number(event.target.value) / 100 })} /><output className="num">{opacity}&nbsp;%</output></label>}
      {heights.length > 1 && <label className="visualization-setting"><span>Slice height</span>
        <input id="field-slice" className="visualization-range" type="range" min={0} max={heights.length - 1} step={1} value={slice} aria-valuetext={heightName(heights[slice])} onChange={event => field.setSliceMm(heights[Number(event.target.value)])} /><output className="num">{heightName(heights[slice])}</output></label>}
      {field.quantity !== 'impedance' && <div className="visualization-setting"><span id="field-scale-name">Scale</span>
        <div id="field-scale" className="segmented" role="group" aria-labelledby="field-scale-name">{SCALES.map(scale => <button key={scale} type="button" aria-pressed={field.scale === scale} onClick={() => field.setScale(scale)}>{SCALE_NAMES[scale]}</button>)}</div></div>}
    </div>}
    <p className="visualization-hint">Keys 1 to 6 switch, N goes to the next place.</p>
  </div>
}
