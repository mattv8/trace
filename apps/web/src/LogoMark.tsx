import { useId } from 'react'

const TOP_FACE = 'M12 1.2L21.5 6.7L12 12.2L2.5 6.7Z'
const LEFT_FACE = 'M2.5 8.1L11.4 13.25V22.8L2.5 17.65Z'
const RIGHT_FACE = 'M21.5 8.1L12.6 13.25V22.8L21.5 17.65Z'
const LEFT_FACE_OPACITY = 0.72
const RIGHT_FACE_OPACITY = 0.45
// Mask luminance, not palette colour: white keeps the face, black cuts the trace and via out of it.
const TOP_TRACE_MASK = 'M3.5 7H20.5M12 7V26'
const TOP_TRACE_TRANSFORM = 'matrix(.39583 .22917 -.39583 .22917 12 1.2)'
const LEFT_TRACE_TRANSFORM = 'matrix(.375 .21667 0 .375 2.5 8.3)'

export function LogoMark({ size }: { size: number }) {
  const prefix = `logo-mark-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
  const topMask = `${prefix}-top`
  const leftMask = `${prefix}-left`
  return (
    <svg
      data-logo-mark
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <mask id={topMask} maskUnits="userSpaceOnUse" x={0} y={0} width={24} height={24}>
          <path fill="white" d="M0 0H24V24H0Z" />
          <path d={TOP_TRACE_MASK} transform={TOP_TRACE_TRANSFORM} fill="none" stroke="black" strokeWidth={4.4} />
        </mask>
        <mask id={leftMask} maskUnits="userSpaceOnUse" x={0} y={0} width={24} height={24}>
          <path fill="white" d="M0 0H24V24H0Z" />
          <g transform={LEFT_TRACE_TRANSFORM}>
            <path d="M11.6 -3V9" stroke="black" strokeWidth={4.4} />
            <circle cx={11.6} cy={13} r={5.4} fill="black" />
            <circle cx={11.6} cy={13} r={2.1} fill="white" />
          </g>
        </mask>
      </defs>
      <path mask={`url(#${topMask})`} d={TOP_FACE} />
      <path mask={`url(#${leftMask})`} d={LEFT_FACE} fillOpacity={LEFT_FACE_OPACITY} />
      <path d={RIGHT_FACE} fillOpacity={RIGHT_FACE_OPACITY} />
    </svg>
  )
}
