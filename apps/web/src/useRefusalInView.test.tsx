import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LabPower } from './LabPower.tsx'
import { LabRecord } from './LabRecord.tsx'
import { createTestPage, FakeNode } from './reactTestPage'
import { useRefusalInView } from './useRefusalInView'

const { globals, place, someTasks } = createTestPage()
const broughtIntoView: string[] = []
let root: Root
beforeEach(() => {
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  vi.spyOn(FakeNode.prototype, 'scrollIntoView').mockImplementation(function (this: FakeNode) { broughtIntoView.push(this.text) })
  broughtIntoView.length = 0
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function Refusal({ text, owner }: { text: string; owner: string }) {
  const refusal = useRefusalInView(text, owner)
  return text ? <p ref={refusal}>{text}</p> : null
}
async function show(text: string, owner = 'one') {
  root.render(<Refusal text={text} owner={owner} />)
  await someTasks()
}

it('brings a refusal into view each time it comes', async () => {
  await show('')
  expect(broughtIntoView).toEqual([])
  await show('Too many runs.')
  await show('Too many runs.')
  expect(broughtIntoView).toEqual(['Too many runs.'])
  await show('')
  await show('Too many runs.')
  await show('Connection lost.')
  expect(broughtIntoView).toEqual(['Too many runs.', 'Too many runs.', 'Connection lost.'])
})

it('moves nothing for a refusal that is only shown again', async () => {
  await show('Too many runs.')
  await show('', 'two')
  await show('Too many runs.', 'one')
  expect(broughtIntoView).toEqual([])
})

it('brings what is wrong with the chip time into view at every press', async () => {
  vi.spyOn(FakeNode.prototype, 'focus')
  root.render(<LabRecord mcuRef="U1" text="ten" onText={() => {}} longestNs={2 ** 53 - 1} isBlocked={false} isBusy={false} isOn={false} places={7} refusal="" onRecord={() => {}} />)
  await someTasks()
  const press = async () => { place.all().find(node => node.nodeName === 'FORM')!.handlers.onSubmit({ preventDefault: () => {} }); await someTasks() }
  await press()
  await press()
  expect(broughtIntoView).toEqual(Array(2).fill('Enter a number of seconds, at least 0.001.'))
})

it('brings the reason of a refused Power on into view at every press, but not that of Restart', async () => {
  const focus = vi.spyOn(FakeNode.prototype, 'focus')
  const power = { label: 'Power on', action: 'on', disabled: false, status: 'Ready.', clock: '', allowS: null } as const
  const answer = async (problem: string, isOwnPress = true) => {
    root.render(<LabPower mcuRef="U1" power={power} problem={problem} isOwnPress={isOwnPress} onPower={() => {}} onAllow={() => {}} />)
    await someTasks()
  }
  for (const problem of ['', 'Too many runs.', '', 'Too many runs.']) await answer(problem)
  expect(broughtIntoView).toEqual(Array(2).fill('Too many runs.'))
  for (const problem of ['', 'Connection lost.']) await answer(problem, false)
  expect(place.text).toContain('Connection lost.')
  expect(broughtIntoView).toHaveLength(2)
  expect(focus).not.toHaveBeenCalled()
})
