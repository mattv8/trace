import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { NoteText } from './noteText.tsx'

const render = (text: string) => renderToStaticMarkup(<NoteText text={text} />)

const link = (href: string, label = href) =>
  `<a href="${href}" target="_blank" rel="noopener noreferrer" title="${href}">${label}</a>`

const repeatTo = (unit: string, length = 8000) => unit.repeat(Math.ceil(length / unit.length)).slice(0, length)

describe('NoteText blocks', () => {
  it('renders optional headings at the requested semantic levels', () => {
    expect(renderToStaticMarkup(<NoteText text={'# One\n## Two\n### Three'} headings />)).toBe('<h4>One</h4><h4>Two</h4><h5>Three</h5>')
    expect(render('# One')).toBe('<p><strong>One</strong></p>')
  })
  it('splits paragraphs at blank lines and breaks single lines', () => {
    expect(render('First line\nsecond line\n\nNext paragraph')).toBe(
      '<p>First line<br/>second line</p><p>Next paragraph</p>',
    )
  })

  it('renders dash and star lines as one bulleted list', () => {
    expect(render('- one\n* two')).toBe('<ul><li>one</li><li>two</li></ul>')
  })

  it('renders numbered lines as an ordered list that starts at the first number', () => {
    expect(render('3. three\n4) four')).toBe('<ol start="3"><li>three</li><li>four</li></ol>')
  })

  it('lets a list follow a paragraph line directly', () => {
    expect(render('Steps:\n- first')).toBe('<p>Steps:</p><ul><li>first</li></ul>')
  })

  it('continues an item with an indented line', () => {
    expect(render('- first\n  still first\n- second')).toBe(
      '<ul><li>first<br/>still first</li><li>second</li></ul>',
    )
  })

  it('keeps indented items in the same list without nesting', () => {
    expect(render('- a\n  - b')).toBe('<ul><li>a</li><li>b</li></ul>')
  })

  it('keeps one list across a blank line between its items', () => {
    expect(render('- a\n\n- b')).toBe('<ul><li>a</li><li>b</li></ul>')
  })

  it('starts a new list when the marker kind changes', () => {
    expect(render('- a\n1. b')).toBe('<ul><li>a</li></ul><ol start="1"><li>b</li></ol>')
  })

  it('shows a heading as a paragraph with strong text', () => {
    expect(render('## Title')).toBe('<p><strong>Title</strong></p>')
  })

  it('shows seven hashes and a hash without a space as typed', () => {
    expect(render('####### Title')).toBe('<p>####### Title</p>')
    expect(render('#Title')).toBe('<p>#Title</p>')
  })
})

describe('NoteText inline', () => {
  it('renders bold', () => {
    expect(render('**Bold** and text')).toBe('<p><strong>Bold</strong> and text</p>')
  })

  it('renders code and shows nothing inside it as formatted', () => {
    expect(render('`a **b** [c](https://example.com)`')).toBe(
      '<p><code>a **b** [c](https://example.com)</code></p>',
    )
  })

  it('lets bold contain code and links', () => {
    expect(render('**`c` and [a](https://example.com)**')).toBe(
      `<p><strong><code>c</code> and ${link('https://example.com', 'a')}</strong></p>`,
    )
  })

  it('shows unmatched and empty markers as typed', () => {
    expect(render('**open')).toBe('<p>**open</p>')
    expect(render('`open')).toBe('<p>`open</p>')
    expect(render('[label](')).toBe('<p>[label](</p>')
    expect(render('****')).toBe('<p>****</p>')
    expect(render('[]()')).toBe('<p>[]()</p>')
    expect(render('``')).toBe('<p>``</p>')
  })

  it('shows a run of three or more backticks as typed', () => {
    expect(render('```js\nconst a = 1\n```')).toBe('<p>```js<br/>const a = 1<br/>```</p>')
  })

  it('shows HTML as text', () => {
    expect(render('<script>alert(1)</script>')).toBe('<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>')
    const image = render('<img src=x onerror=alert(1)>')
    expect(image).toBe('<p>&lt;img src=x onerror=alert(1)&gt;</p>')
    expect(image).not.toContain('<img')
  })
})

describe('NoteText links', () => {
  it('links a labelled web address', () => {
    expect(render('[docs](https://example.com/a)')).toBe(`<p>${link('https://example.com/a', 'docs')}</p>`)
  })

  it('links a bare web address and leaves sentence punctuation out of it', () => {
    expect(render('see https://example.com/docs.')).toBe(
      `<p>see ${link('https://example.com/docs')}.</p>`,
    )
    expect(render('Try http://a.test, then https://b.test! Or https://c.test?')).toBe(
      `<p>Try ${link('http://a.test')}, then ${link('https://b.test')}! Or ${link('https://c.test')}?</p>`,
    )
  })

  it('leaves an unmatched closing bracket or parenthesis out of a bare address', () => {
    expect(render('(see https://example.com/a)')).toBe(`<p>(see ${link('https://example.com/a')})</p>`)
    expect(render('[https://example.com]')).toBe(`<p>[${link('https://example.com')}]</p>`)
  })

  it('keeps a balanced parenthesis inside a bare address', () => {
    expect(render('https://en.wikipedia.org/wiki/Trace_(tool)')).toBe(
      `<p>${link('https://en.wikipedia.org/wiki/Trace_(tool)')}</p>`,
    )
  })

  it('does not link javascript, data, protocol-relative or other schemes', () => {
    for (const text of [
      '[x](javascript:void)',
      '[x](javascript:alert(1))',
      '[x](data:text/html,hi)',
      '[x](//example.com)',
      'javascript:alert(1)',
      'data:text/html,hi',
      '//example.com',
      'ftp://example.com',
    ]) {
      expect(render(text), text).not.toContain('<a')
    }
    expect(render('[x](javascript:void)')).toBe('<p>[x](javascript:void)</p>')
  })
})

describe('NoteText agent note', () => {
  it('renders a realistic mixed note', () => {
    const note = [
      '## Hand-off',
      'Kept the **regulator** on U3. Datasheet: https://www.ti.com/lit/ds/tps2116.pdf',
      '',
      '- Checked `R12` value',
      '  against the BOM',
      '- Open: confirm [the layout](https://example.com/layout)',
      '',
      '1. Rerun the review',
      '2. Ask Dana',
    ].join('\n')

    expect(render(note)).toBe(
      '<p><strong>Hand-off</strong></p>' +
        `<p>Kept the <strong>regulator</strong> on U3. Datasheet: ${link('https://www.ti.com/lit/ds/tps2116.pdf')}</p>` +
        `<ul><li>Checked <code>R12</code> value<br/>against the BOM</li><li>Open: confirm ${link('https://example.com/layout', 'the layout')}</li></ul>` +
        '<ol start="1"><li>Rerun the review</li><li>Ask Dana</li></ol>',
    )
  })
})

describe('NoteText hostile input', () => {
  const units = ['*', '**', '`', '[', '[a](', '[a](http://', '- ', '# ', 'http://']

  it.each(units)('renders 8,000 characters of %j', (unit) => {
    const text = repeatTo(unit)
    expect(render(text).length).toBeGreaterThan(0)
  })

  it('renders a long run of bold markers consistently', () => {
    const text = '**'.repeat(4000)
    expect(render(text)).toBe(`<p>${'<strong>*</strong>'.repeat(1600)}</p>`)
  })
})
