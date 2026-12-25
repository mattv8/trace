import { useEffect, useMemo, useState } from 'react'
import type { LabDiagnostic, LabInfo, LabReport, LabSettings, LabSimulationSpec } from './lab'
import { canRunWith, conflictingSource, generatorBench, generatorFromSettings, generatorRefusal, generatorSettings, generatorTargets, newGenerator, withTarget } from './labGenerator'
import type { Generator, GeneratorBench } from './labGenerator'
import { showGeneratorConflict } from './LabGenerator.tsx'
import type { Project } from './types'

/** `bench` and `corner` are those of the result on screen when the pad was chosen. */
export type GeneratorPad = { ref: string; pad: string; bench?: string; corner?: string }

type Options = {
  project: Project
  info: LabInfo | null
  settings: LabSettings
  // A new object asks once to connect the generator to that pad.
  request?: GeneratorPad | null
  onOpen: () => void
  onSettings: (settings: LabSettings) => void
}

// Outlives the page part, so coming back to Lab does not answer an old request again.
const answered = new WeakSet<GeneratorPad>()

/** The signal generator of the chosen bench. Each bench keeps its own while the page is open. */
export function useLabGenerator({ project, info, settings, request, onOpen, onSettings }: Options) {
  const [generators, setGenerators] = useState<Record<string, Generator>>({})
  const [refusal, setRefusal] = useState<{ key: string; diagnostic: LabDiagnostic } | null>(null)
  const [focusRequests, setFocusRequests] = useState(0)
  const { components } = project.design
  const spec = (project.design as { simulation_spec?: LabSimulationSpec }).simulation_spec
  const targets = useMemo(() => generatorTargets(components), [components])
  const keyOf = (benchId: string) => `${project.name}\0${benchId}`

  function benchOf({ bench: id, corner }: LabSettings): GeneratorBench | null {
    const bench = info?.profile === 'general' ? info.benches?.find(item => item.id === id) : undefined
    return bench?.analysis ? generatorBench(bench, String(corner), spec, targets) : null
  }

  const bench = useMemo(() => benchOf(settings), [info, settings.bench, settings.corner, spec, targets])
  const key = bench ? keyOf(bench.id) : ''
  const kept = generators[key]
  const generator = useMemo(() => kept ?? (bench && newGenerator(bench)), [kept, bench])
  const ready = useMemo(() => !generator || !bench || canRunWith(generator, bench), [generator, bench])

  const conflict = useMemo(() => generator && bench ? conflictingSource(generator, bench) : undefined, [generator, bench])
  const blockedReason = conflict ? `${conflict.net} already has a source. Choose above how to connect.` : 'Complete the signal generator to run.'

  function keep(benchId: string, next: Generator) {
    setGenerators(current => ({ ...current, [keyOf(benchId)]: next }))
    setRefusal(null)
  }

  function show(benchId: string, next: Generator) {
    keep(benchId, next)
    onOpen()
    setFocusRequests(count => count + 1)
  }

  /** Puts the bench of a result into the form. Without a usable one the form keeps its own. */
  function takeBench(id?: string | number, corner?: string | number): GeneratorBench | null {
    if (id === undefined || corner === undefined) return bench
    const pair = { bench: id, corner }
    const target = benchOf(pair)
    if (!target || !info?.benches?.find(item => item.id === id)?.corners.includes(String(corner))) return bench
    onSettings(pair)
    return target
  }

  function connect({ ref, pad, bench: shown, corner }: GeneratorPad) {
    const target = takeBench(shown, corner)
    if (target) show(target.id, withTarget({ ...(generators[keyOf(target.id)] ?? newGenerator(target)), on: true }, `${ref}.${pad}`))
  }

  function reuse(sent: LabSettings) {
    const target = takeBench(sent.bench, sent.corner)
    if (target) show(target.id, generatorFromSettings(sent, target))
  }

  useEffect(() => {
    if (!request || !info || answered.has(request)) return
    answered.add(request)
    connect(request)
  }, [request, info])

  useEffect(() => {
    if (!focusRequests) return
    const field = document.getElementById('lab-generator-target')
    field?.scrollIntoView({ block: 'center' })
    field?.focus({ preventScroll: true })
    showGeneratorConflict()
  }, [focusRequests])

  return {
    generator, bench, ready, blockedReason, connect, reuse,
    refusal: refusal?.key === key ? refusal.diagnostic : undefined,
    change: (next: Generator) => { if (bench) keep(bench.id, next) },
    runSettings: (): LabSettings => generator && bench ? generatorSettings(generator, bench) : {},
    // Whether the server refused the run because of the generator.
    readRefusal(report: LabReport): boolean {
      const diagnostic = report.status === 'unavailable' ? generatorRefusal(report.diagnostics) : undefined
      setRefusal(diagnostic ? { key, diagnostic } : null)
      return !!diagnostic
    },
  }
}
