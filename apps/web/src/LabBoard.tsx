import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { parseBoard } from './boardGeometry'
import type { HumanIoPart } from './firmwareLive'
import { grow, labelLayouts, markName, marks, staticView, topLayers, type Mark } from './labBoard'
import type { IoReading } from './labHumanIo'
import { layerOpacity } from './LayoutCanvas'
import { stackOrder } from './layoutView'
import { useTheme } from './theme'
import type { Project } from './types'
import { useHold } from './useHold'
import { useLayerAssets } from './useLayerAssets'
import './LabBoard.css'

type Props = {
  project: Project; jobId: string; files: string[]
  load(jobId: string, file: string): Promise<Blob>
  readings: IoReading[]; live: boolean; pressed: ReadonlySet<string>
  blocked(part: HumanIoPart): string; onPress(part: HumanIoPart): void; onRelease(ref: string): void
  restart?: { available: boolean; run(): void }
  linkedGpios?: ReadonlySet<number>; onHoverGpio?(gpio: number | null): void
}

function BoardMark({ mark, label, pixelsPerUnit, live, pressed, blocked, onPress, onRelease, restart, linkedGpios, onHoverGpio }: Pick<Props, 'live' | 'pressed' | 'blocked' | 'onPress' | 'onRelease' | 'restart' | 'linkedGpios' | 'onHoverGpio'> & { mark: Mark; label: ReturnType<typeof labelLayouts>[number]; pixelsPerUnit: number }) {
  const { reading } = mark
  const { part, state } = reading
  const button = live && part.kind === 'button' && part.traced
  const reset = part.kind === 'reset' && !!restart
  const reason = button ? blocked(part) : ''
  const held = pressed.has(part.ref)
  const hold = useHold<SVGGElement>({ part, reason: button ? reason : 'Unavailable', onPress, onRelease })
  const box = grow(mark.box, (button && !reason ? 44 : 24) / pixelsPerUnit)
  const name = reset ? `Restart, ${part.ref}` : button ? `Press ${part.label || part.ref}, ${part.ref}${reason ? `. ${reason}` : ''}` : markName(mark)
  return <g className="lab-board-mark" data-io-mark={part.ref} data-io-kind={part.kind} data-io-state={state} data-linked={part.gpio !== null && linkedGpios?.has(part.gpio) ? 'true' : undefined}
    role={button || reset ? 'button' : 'img'} tabIndex={button || reset ? 0 : undefined} aria-label={name}
    aria-pressed={button && !reason ? held : undefined} aria-disabled={(button && !!reason) || (reset && !restart?.available) || undefined}
    {...(button ? hold : reset ? {
      onClick: () => { if (restart?.available) restart.run() },
      onKeyDown: (event: React.KeyboardEvent<SVGGElement>) => {
        if ((event.key === 'Enter' || event.key === ' ') && !event.repeat) { event.preventDefault(); if (restart?.available) restart.run() }
      },
    } : {})}
    onMouseEnter={() => { if (part.gpio !== null) onHoverGpio?.(part.gpio) }} onMouseLeave={() => onHoverGpio?.(null)}
    onFocus={() => { if (part.gpio !== null) onHoverGpio?.(part.gpio) }}
    onBlur={event => { if (button) hold.onBlur?.(event); if (!event.currentTarget.contains(event.relatedTarget)) onHoverGpio?.(null) }}>
    <rect className="lab-board-ring" x={box.x} y={box.y} width={box.width} height={box.height} vectorEffect="non-scaling-stroke" />
    <g className="lab-board-label" aria-hidden="true">
      <rect className="lab-board-label-chip" x={label.x} y={label.y} width={label.width} height={label.height} vectorEffect="non-scaling-stroke" />
      <text x={label.x + label.width / 2} y={label.y + label.height / 2} textAnchor="middle" dominantBaseline="central" style={{ fontSize: `calc(var(--text-xs) / ${pixelsPerUnit})` }}>{label.text}</text>
    </g>
  </g>
}

export function LabBoard({ project, jobId, files, load, readings, live, pressed, blocked, onPress, onRelease, restart, linkedGpios, onHoverGpio }: Props) {
  const fileKey = JSON.stringify(files)
  const view = useMemo(() => staticView(topLayers(JSON.parse(fileKey) as string[])), [fileKey])
  const { resolved } = useTheme()
  const identity = `${project.name}\0${jobId}`
  const currentIdentity = useRef(identity)
  currentIdentity.current = identity
  const [boardResult, setBoardResult] = useState<{ identity: string; ok: boolean }>()
  const trackedLoad = useCallback(async (id: string, file: string) => {
    try {
      const blob = await load(id, file)
      if (file === 'board.kicad_pcb') {
        const result = parseBoard(await blob.text())
        if (currentIdentity.current === identity) setBoardResult({ identity, ok: result.ok })
      }
      return blob
    } catch (error) {
      if (file === 'board.kicad_pcb' && currentIdentity.current === identity) setBoardResult({ identity, ok: false })
      throw error
    }
  }, [identity, load])
  const assets = useLayerAssets({ project, jobId, files, view, load: trackedLoad, resolvedTheme: resolved })
  const svg = useRef<SVGSVGElement>(null)
  const [size, setSize] = useState({ width: 0, height: 0 })
  const boardFailed = !files.includes('board.kicad_pcb') || (boardResult?.identity === identity && !boardResult.ok)
  const settled = view.layers.every(layer => ['ready', 'empty', 'failed'].includes(assets.states[layer.name]?.status))
  const hasLayer = view.layers.some(layer => !!assets.assets[layer.name] && !assets.assets[layer.name].empty)
  const allFailed = !view.layers.length || (settled && !hasLayer)
  const ready = !!assets.board && settled && hasLayer
  useEffect(() => {
    const element = svg.current
    if (!element || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(entries => setSize({ width: entries[0].contentRect.width, height: entries[0].contentRect.height }))
    observer.observe(element)
    return () => observer.disconnect()
  }, [ready])
  const [x, y, width, height] = assets.viewBox
  const pixelsPerUnit = size.width && size.height
    ? Math.max(0.0001, Math.min((size.width - 36) / width, (size.height - 36) / height))
    : 1
  const margin = 18 / pixelsPerUnit
  const boardMarks = assets.board ? marks(readings, assets.board, assets.viewBox, project.design.components) : []
  const labels = labelLayouts(boardMarks, assets.viewBox, pixelsPerUnit)
  const failed = boardFailed || allFailed
  return <figure id="lab-board" className="lab-board">
    {failed ? <p className="empty-state" data-inline>The board picture could not be loaded. The tiles show the same parts.</p>
      : !ready ? <p className="empty-state" data-inline>Loading the board…</p>
        : <svg ref={svg} className="lab-board-picture" role="group" aria-label="Board, top side" viewBox={[x - margin, y - margin, width + 2 * margin, height + 2 * margin].join(' ')}>
          {stackOrder(view.layers, false).map(layer => {
            const asset = assets.assets[layer.name]
            return asset && !asset.empty ? <image key={layer.name} data-layer-image={layer.name} href={asset.url} x={x} y={y} width={width} height={height} opacity={layerOpacity(layer.name, null, false)} /> : null
          })}
          <rect x={x} y={y} width={width} height={height} fill="var(--color-canvas)" opacity={0.35} />
          {boardMarks.map((mark, index) => <BoardMark key={mark.reading.part.ref} mark={mark} label={labels[index]} pixelsPerUnit={pixelsPerUnit} live={live} pressed={pressed} blocked={blocked} onPress={onPress} onRelease={onRelease} restart={restart} linkedGpios={linkedGpios} onHoverGpio={onHoverGpio} />)}
        </svg>}
    <figcaption className="muted">Drawn from the board layers, not a photo of the board.</figcaption>
  </figure>
}
