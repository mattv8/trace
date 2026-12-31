// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { fieldColours, type FieldColours, type FieldGround } from './fieldPicture'

export const tokensCss = readFileSync(new URL('./styles/tokens.css', import.meta.url), 'utf8') as string

/** The colours of the page without a browser, for tests. */
export function testColours(appearance: 'light' | 'dark', ground: FieldGround = 'canvas'): FieldColours {
  return fieldColours(token => {
    const value = new RegExp(`${token}:\\s*(light-dark\\([^)]*\\)|#\\w+)`).exec(tokensCss)?.[1] ?? ''
    const both = /light-dark\((#\w+),\s*(#\w+)\)/.exec(value)
    return both ? both[appearance === 'light' ? 1 : 2] : value
  }, ground)
}
