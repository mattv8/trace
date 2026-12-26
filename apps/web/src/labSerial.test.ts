// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { fromBase64, plainText, serialNote, splitUnfinishedEscape, terminalTheme, TERMINAL_TOKENS } from './labSerial'

describe('serial text', () => {
  it('strips terminal controls without interpreting markup', () => {
    expect(plainText('\x1b[31mred\x1b[0m \x1b]8;;https://example.org\x07link\x1b]8;;\x1b\\ \x1b]52;c;secret\x07end\x1b\r\n\0<b>x</b>'))
      .toBe('red link end\n<b>x</b>')
  })

  it('maps every theme key through the reader', () => {
    const theme = terminalTheme(token => `read:${token}`)
    expect(Object.keys(theme)).toHaveLength(20)
    for (const [key, token] of Object.entries(TERMINAL_TOKENS)) expect(theme[key]).toBe(`read:${token}`)
    expect(theme.brightRed).toBe('read:--term-red')
    expect(theme.cursor).toBe('read:--term-foreground')
    expect(theme.selectionBackground).toBe('read:--color-accent-soft')
  })

  it('decodes base64', () => {
    expect(Array.from(fromBase64('aMOp'))).toEqual([104, 195, 169])
  })

  it('splits off a control sequence that is not finished', () => {
    for (const escape of ['\x1b', '\x1b[', '\x1b[31', '\x1b]0;title', '\x1b]0;title\x1b']) expect(splitUnfinishedEscape(`a${escape}`)).toEqual({ whole: 'a', escape })
    for (const whole of ['a', 'a\x1b[31m', 'a\x1b]0;title\x07', 'a\x1b[31\n']) expect(splitUnfinishedEscape(whole)).toEqual({ whole, escape: '' })
    const endless = `\x1b]0;${'t'.repeat(5000)}`
    expect(splitUnfinishedEscape(`a${endless}`)).toEqual({ whole: 'a', escape: '\x1b]' })
    expect(splitUnfinishedEscape(`a${endless}\x1b`)).toEqual({ whole: 'a', escape: '\x1b]\x1b' })
  })

  it('describes truncated, empty and complete output', () => {
    expect(serialNote(65536, 215040, true, false)).toBe('Showing the first 64 KiB of 210 KiB.')
    expect(serialNote(1048576, 1572864, true, false)).toBe('Showing the first 1.0 MiB of 1.5 MiB.')
    expect(serialNote(0, 0, false, true)).toBe('Nothing printed yet.')
    expect(serialNote(0, 0, false, false)).toBe('No serial output stored. Runs that ended in an error, and runs from before v0.21.0, have none.')
    expect(serialNote(1, 1, false, false)).toBe('')
  })
})

it('terminal colours contrast with both canvas colours', () => {
  const css = readFileSync(new URL('./styles/tokens.css', import.meta.url), 'utf8') as string
  const colors = [...css.matchAll(/--term-([\w-]+): light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)/g)]
  expect(colors).toHaveLength(10)
  const luminance = (hex: string) => {
    const channels = [1, 3, 5].map(index => parseInt(hex.slice(index, index + 2), 16) / 255)
      .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
    return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722
  }
  for (const [, , light, dark] of colors) {
    expect((1.05) / (luminance(light) + 0.05)).toBeGreaterThanOrEqual(4.5)
    expect((luminance(dark) + 0.05) / (luminance('#111111') + 0.05)).toBeGreaterThanOrEqual(4.5)
  }
})
