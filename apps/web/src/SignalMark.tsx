import type { ScopeSignal } from './labChannels'

export function SignalMark({ signal, x = 0, y = 0 }: { signal: Pick<ScopeSignal, 'number' | 'color' | 'shape'>; x?: number; y?: number }) {
  const { number, color, shape = 'circle' } = signal
  const outline = { fill: color, stroke: 'var(--color-canvas)', strokeWidth: 1.5 }
  return <g transform={`translate(${x} ${y})`} data-signal-mark={number ?? shape}>
    {number !== null ? <>
      <rect x={-6} y={-6} width={12} height={12} rx={3} {...outline} />
      <text textAnchor="middle" dominantBaseline="central" fill="var(--color-canvas)" fontSize={10} fontWeight="bold">{number}</text>
    </> : shape === 'circle' ? <circle r={4.5} {...outline} />
      : shape === 'square' ? <rect x={-4.5} y={-4.5} width={9} height={9} {...outline} />
        : <polygon points={shape === 'triangle' ? '0,-5 5,4 -5,4' : '0,-5 5,0 0,5 -5,0'} {...outline} />}
  </g>
}
