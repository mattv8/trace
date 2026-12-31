import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApi } from './api'
import { decodeTrace } from './fieldApi'

afterEach(() => vi.unstubAllGlobals())

function traceBytes(axis: number[], values: number[]) {
  const buffer = new ArrayBuffer(axis.length * 8 + values.length * 4)
  new Float64Array(buffer, 0, axis.length).set(axis)
  new Float32Array(buffer, axis.length * 8).set(values)
  return buffer
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('a full trace', () => {
  it('has its axis and values, and both parts for ac', () => {
    expect(decodeTrace(traceBytes([0, 1e-9, 5e-7], [5, 4.5, 4.75]), { points: 3, complex: false }))
      .toEqual({ x: Float64Array.of(0, 1e-9, 5e-7), values: Float32Array.of(5, 4.5, 4.75), imaginary: null })
    expect(decodeTrace(traceBytes([1e4, 1e6], [1, -2, 3, -4]), { points: 2, complex: true }))
      .toEqual({ x: Float64Array.of(1e4, 1e6), values: Float32Array.of(1, 3), imaginary: Float32Array.of(-2, -4) })
  })
  it('is refused when it is cut short', () => {
    expect(() => decodeTrace(traceBytes([0, 1], [5]), { points: 2, complex: false })).toThrow('incomplete')
  })
})

it('uses the field routes with encoded names', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('')
  const base = '/api/projects/a%2Fb/lab/results/id'
  await api.labFields('a/b', 'id')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/fields`, expect.anything())
  await api.labFieldsRun('a/b', 'id', { detail: 'fine' })
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/fields`, expect.objectContaining({ method: 'POST', body: '{"detail":"fine"}' }))
  await api.labTraces('a/b', 'id')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/traces`, expect.anything())
  await api.labImpedance('a/b', 'id', 'USB D+')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/impedance?net=USB%20D%2B`, expect.anything())
  await api.labImpedanceRun('a/b', 'id', 'CLK')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/impedance?net=CLK`, expect.objectContaining({ method: 'POST' }))
  await api.labTraces('a/b', 'id', 'k/1')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/traces?data_id=k%2F1`, expect.anything())
  await api.labImpedance('a/b', 'id', 'CLK', 'k/1')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/impedance?net=CLK&data_id=k%2F1`, expect.anything())
  await api.labImpedanceRun('a/b', 'id', 'CLK', 'k/1')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/impedance?net=CLK&data_id=k%2F1`, expect.objectContaining({ method: 'POST' }))
  await expect(api.labTrace('a/b', 'id', { id: 'v', points: 1, complex: false }, 'k/1')).rejects.toThrow('incomplete')
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/traces/v?data_id=k%2F1`, expect.anything())
  fetcher.mockResolvedValue(new Response(traceBytes([0], [5])))
  const { signal } = new AbortController()
  await expect(api.labTrace('a/b', 'id', { id: 'v:J2.1', points: 1, complex: false }, null, signal)).resolves.toEqual({ x: Float64Array.of(0), values: Float32Array.of(5), imaginary: null })
  expect(fetcher).toHaveBeenLastCalledWith(`${base}/traces/v%3AJ2.1`, expect.objectContaining({ signal }))
})

it('keeps viewers from starting anything', async () => {
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('', () => false)
  await expect(api.labFieldsRun('board', 'id', {})).rejects.toMatchObject({ status: 403 })
  await expect(api.labImpedanceRun('board', 'id', 'CLK')).rejects.toMatchObject({ status: 403 })
  expect(fetcher).not.toHaveBeenCalled()
})
