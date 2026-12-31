import { PCBWAY_PROCESS_OPTIONS, pcbwaySummary } from './package'
import { colorLabel, gap, isPadSpacing, nextStep, type Limit, type Pair, type Status } from './padSpacingData'
import './PadSpacing.css'

const labels: Record<Status, string> = { below: 'Below minimum', depends: 'Depends on choices', unverified: 'Not verified' }

function PairDescription({ pair }: { pair: Pair }) {
  return <>{`Pads ${pair.pads.join(' and ')} · ${pair.side} side · ${pair.exact ? '' : 'At least '}${gap(pair.gap_mm)}`}</>
}

function LimitRows({ limits }: { limits: Limit[] }) {
  const processOrder = (process: string) => {
    const index = PCBWAY_PROCESS_OPTIONS.findIndex(([value]) => value === process)
    return index < 0 ? PCBWAY_PROCESS_OPTIONS.length : index
  }
  const ordered = [...limits].sort((a, b) => processOrder(a.process) - processOrder(b.process)
    || a.outer_copper_oz - b.outer_copper_oz || a.minimum_mm - b.minimum_mm)
  return <ul>{ordered.map(limit => {
    const process = PCBWAY_PROCESS_OPTIONS.find(([value]) => value === limit.process)?.[1] ?? limit.process
    return <li key={`${limit.process}-${limit.outer_copper_oz}-${limit.minimum_mm}`} data-pad-spacing-limit>
      {`${gap(limit.minimum_mm)} · ${process} · ${limit.outer_copper_oz} oz · ${limit.colors.map(colorLabel).join(', ')}`}
    </li>
  })}</ul>
}

function PublishedLimits({ limits, summary }: { limits: Limit[]; summary: string[] }) {
  if (!limits.length) return <>None published{summary.length ? ` for ${summary.join(', ')}` : ''}</>
  if (limits.length <= 3) return <LimitRows limits={limits} />
  const values = limits.map(limit => limit.minimum_mm)
  const range = `${gap(Math.min(...values)).replace(' mm', '')} to ${gap(Math.max(...values))}`
  return <details><summary>{range}</summary><LimitRows limits={limits} /></details>
}

export function PadSpacing({ refName, value, onOpenTarget }: { refName?: string; value: unknown; onOpenTarget?: () => void }) {
  if (!isPadSpacing(value)) return null
  const [first, ...others] = value.pairs
  const summary = pcbwaySummary({ profile: 'pcbway', pcbway: value.choices })
  const canChoose = value.status === 'depends' || (value.status === 'below' && value.compatible_colors.length > 0)
  return <div className="pad-spacing" data-pad-spacing={refName ?? ''} data-pad-spacing-status={value.status}>
    <span className="badge" data-status="warning">{labels[value.status]}</span>
    <dl className="kv">
      <dt>Next step</dt><dd>{nextStep(value)} {canChoose && onOpenTarget && <button type="button" className="btn" data-variant="link" data-open-stage="package" onClick={onOpenTarget}>Open manufacturing target →</button>}</dd>
      {first && !first.exact && <><dt>Copper gap</dt><dd>At least {gap(first.gap_mm)} (measured to an outline around the pad)</dd></>}
      {value.minimum_mm !== null
        ? <><dt>Minimum for a mask bridge</dt><dd>{gap(value.minimum_mm)}{summary.length ? ` for ${summary.join(', ')}` : ''}</dd></>
        : <><dt>Limits for a mask bridge</dt><dd><PublishedLimits limits={value.limits} summary={summary} /></dd></>}
      {!!value.unmeasured_pads.length && <><dt>Unmeasured pads</dt><dd>{value.unmeasured_pads.join(', ')}</dd></>}
      <dt>Source</dt><dd>
        <a className="btn" data-variant="link" href={value.source} target="_blank" rel="noopener noreferrer" aria-label="PCBWay pad spacing source (opens in new tab)">PCBWay ↗</a>
        {' · limits read '}{value.verified_on}
      </dd>
    </dl>
    {!!others.length && <details>
      <summary>Other affected pairs ({others.length})</summary>
      <ul>{others.map(pair => <li key={`${pair.side}-${pair.pads.join('-')}-${pair.exact}-${pair.gap_mm}`}><PairDescription pair={pair} />{pair.status !== value.status && ` · ${labels[pair.status]}`}</li>)}</ul>
    </details>}
  </div>
}
