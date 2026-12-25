import { useState } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { useLayoutView } from './useLayoutView'

const RENDERS = ['pcb-F_Cu.svg', 'pcb-B_Cu.svg', 'pcb-Edge_Cuts.svg']

/** Measures on a board, then its files change step by step. A hook may correct its state once per step, so every step renders twice. */
function measuringThrough(steps: string[][]): boolean[] {
  const seen: boolean[] = []
  function Steps() {
    const [pass, setPass] = useState(0)
    const step = Math.floor(pass / 2)
    const view = useLayoutView('plane-feed', steps[step])
    if (pass === 0) view.startMeasure()
    seen[step] = view.measuring
    if (pass < steps.length * 2 - 1) setPass(pass + 1)
    return null
  }
  renderToStaticMarkup(<Steps />)
  return seen
}

it('ends measuring for good when the renders go away', () => {
  expect(measuringThrough([RENDERS, RENDERS])).toEqual([true, true])
  expect(measuringThrough([RENDERS, [], RENDERS])).toEqual([true, false, false])
})
