import { expect, it } from 'vitest'
import { adaptSvgForLightGround } from './kicadColors'

const fixture = [
  '<g style="fill:#000000; fill-opacity:1.0000;stroke:#000000; stroke-opacity:1.0000;"><path d="M0 0 L1 1" /></g>',
  '<g style="fill:none; stroke:#F2EDA1; stroke-width:0.1200;"><path d="M0 0 L1 1" /></g>',
  '<g style="fill:#E8B2A7; fill-opacity:1.0000; stroke:none;"><path d="M0 0 L1 1" /></g>',
  '<g style="fill:none; stroke:#D0D2CD;"><path d="M0 0 L1 1" /></g>',
  '<g style="fill:#C83434; stroke:#C83434;"><circle cx="1" cy="1" r="1" /></g>',
  '<g style="fill:#D864FF; fill-opacity:0.4000; stroke:none;"><circle cx="1" cy="1" r="1" /></g>',
  '<g style="fill:none; stroke:#C872AB;"><path d="M0 0 L1 1" /></g>',
  '<g style="fill:#FFFFFF; fill-opacity:1.0000; stroke:none;"><circle cx="3" cy="6" r="0.5" /></g>',
  '<title>#F2EDA1 in a title is not a style</title>',
].join('\n')

const expected = fixture
  .replace('stroke:#F2EDA1', 'stroke:#6B6300')
  .replace('fill:#E8B2A7', 'fill:#8A4B3C')
  .replace('stroke:#D0D2CD', 'stroke:#4A4C47')

it('replaces the three KiCad ground colours in fill and stroke declarations only', () => {
  expect(adaptSvgForLightGround(fixture)).toBe(expected)
})

it('keeps copper, mask, black, white and title text byte for byte', () => {
  const adapted = adaptSvgForLightGround(fixture)
  expect(adapted).toContain('<g style="fill:#C83434; stroke:#C83434;">')
  expect(adapted).toContain('<g style="fill:#D864FF; fill-opacity:0.4000; stroke:none;">')
  expect(adapted).toContain('<g style="fill:none; stroke:#C872AB;">')
  expect(adapted).toContain('<g style="fill:#000000; fill-opacity:1.0000;stroke:#000000; stroke-opacity:1.0000;">')
  expect(adapted).toContain('<g style="fill:#FFFFFF; fill-opacity:1.0000; stroke:none;">')
  expect(adapted).toContain('<title>#F2EDA1 in a title is not a style</title>')
})

it('matches colours case-insensitively', () => {
  expect(adaptSvgForLightGround('<g style="fill:none; stroke:#f2eda1;"></g>')).toBe(
    '<g style="fill:none; stroke:#6B6300;"></g>',
  )
})

it('replaces back-to-back declarations without a separating space', () => {
  expect(adaptSvgForLightGround('<g style="fill:#F2EDA1;stroke:#F2EDA1"></g>')).toBe(
    '<g style="fill:#6B6300;stroke:#6B6300"></g>',
  )
})

it('leaves title text that looks like a declaration unchanged', () => {
  expect(adaptSvgForLightGround('<title>stroke:#F2EDA1</title>')).toBe('<title>stroke:#F2EDA1</title>')
})

it('returns the whole output identical when only text outside style attributes matches', () => {
  const svg = '<title>stroke:#F2EDA1</title>\n<text>fill:#E8B2A7</text>'
  expect(adaptSvgForLightGround(svg)).toBe(svg)
})

it('is idempotent', () => {
  const once = adaptSvgForLightGround(fixture)
  expect(adaptSvgForLightGround(once)).toBe(once)
})

it('returns input without table colours identical', () => {
  const svg = '<svg><g style="fill:#C83434; stroke:#FFFFFF;"></g></svg>'
  expect(adaptSvgForLightGround(svg)).toBe(svg)
})
