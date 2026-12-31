import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { build } from './generator.js'

function fixture() {
  const root = mkdtempSync(join(tmpdir(), 'trace-guides-'))
  for (const dir of ['content', 'shots']) mkdirSync(join(root, dir))
  writeFileSync(join(root, 'nav.json'), JSON.stringify({ Guides: ['connect'] }))
  writeFileSync(join(root, 'content/index.md'), '# Guides\n\nWelcome.\n\n[Connect](/docs/connect/)\n')
  writeFileSync(join(root, 'content/connect.md'), '# Connect\n\nStart here.\n\n![Connection guide](shot:connect)\n')
  for (const mode of ['light', 'dark']) writeFileSync(join(root, `shots/connect-${mode}.webp`), 'fixture')
  return root
}

test('builds canonical pages and theme-aware screenshots', () => {
  const root = fixture()
  try {
    build(root)
    const page = readFileSync(join(root, 'dist/docs/connect/index.html'), 'utf8')
    assert.match(page, /\/docs\/assets\/connect-dark\.webp/)
    assert.match(page, /alt="Connection guide"/)
    assert.match(page, /href="\/docs\/assets\/connect-dark\.webp"/)
    assert.match(page, /href="\/docs\/assets\/connect-light\.webp"/)
    assert.match(page, /aria-label="Open full-size: Connection guide"/)
    assert.match(page, /aria-current="page"/)
    assert.match(readFileSync(join(root, 'dist/docs/index.html'), 'utf8'), /<title>Guides/)
    for (const mode of ['light', 'dark']) {
      assert.equal(readFileSync(join(root, `dist/docs/assets/connect-${mode}.webp`), 'utf8'), 'fixture')
    }
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('navigation accepts safe new slugs and rejects traversal or reserved slugs', () => {
  const root = fixture()
  try {
    writeFileSync(join(root, 'nav.json'), JSON.stringify({ Guides: ['new-guide'] }))
    writeFileSync(join(root, 'content/index.md'), '# Guides\n\nWelcome.\n')
    writeFileSync(join(root, 'content/new-guide.md'), '# New guide\n\n![Guide](shot:connect)\n')
    build(root)
    assert.ok(readFileSync(join(root, 'dist/docs/new-guide/index.html')))
    for (const slug of ['../private', 'index', 'assets', 'Bad', 'a/b', '', '-bad', 'bad-']) {
      writeFileSync(join(root, 'nav.json'), JSON.stringify({ Guides: [slug] }))
      assert.throws(() => build(root), /navigation/i)
    }
    writeFileSync(join(root, 'nav.json'), JSON.stringify({ Guides: ['connect', 'connect'] }))
    assert.throws(() => build(root), /navigation/i)
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('first circuit requires a screenshot', () => {
  const root = fixture()
  try {
    writeFileSync(join(root, 'nav.json'), JSON.stringify({ Guides: ['first-circuit'] }))
    writeFileSync(join(root, 'content/index.md'), '# Guides\n\nWelcome.\n')
    writeFileSync(join(root, 'content/first-circuit.md'), '# First circuit\n\nStart here.\n')
    assert.throws(() => build(root), /missing shot/i)
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('rejects links outside the public pages', () => {
  const root = fixture()
  try {
    writeFileSync(join(root, 'content/index.md'), '# Guides\n\n[Secret](/docs/private/)\n')
    assert.throws(() => build(root), /link/i)
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('rejects missing screenshot files', () => {
  const root = fixture()
  try {
    for (const mode of ['light', 'dark']) {
      const path = join(root, `shots/connect-${mode}.webp`)
      rmSync(path)
      assert.throws(() => build(root), new RegExp(`Missing shot: connect-${mode}\\.webp`))
      writeFileSync(path, 'fixture')
    }
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('rejects empty screenshot alt', () => {
  const root = fixture()
  try {
    writeFileSync(join(root, 'content/connect.md'), '# Connect\n\n![](shot:connect)\n')
    assert.throws(() => build(root), /alt/i)
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('escapes untrusted text in generated HTML', () => {
  const root = fixture()
  try {
    writeFileSync(join(root, 'nav.json'), JSON.stringify({ 'Guides "<script>': ['connect'] }))
    writeFileSync(join(root, 'content/connect.md'), '# Connect\n\n![x" onerror="alert(1)](shot:connect)\n\n```\n<script>alert("x")</script>\n```\n')
    build(root)
    const page = readFileSync(join(root, 'dist/docs/connect/index.html'), 'utf8')
    assert.match(page, /Guides &quot;&lt;script&gt;/)
    assert.match(page, /alt="x&quot; onerror=&quot;alert\(1\)"/)
    assert.match(page, /&lt;script&gt;alert\(&quot;x&quot;\)&lt;\/script&gt;/)
    assert.doesNotMatch(page, /<script>alert/)
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('rejects raw HTML and non-shot images', () => {
  const root = fixture()
  try {
    writeFileSync(join(root, 'content/index.md'), '# Guides\n\n<script>alert(1)</script>\n')
    assert.throws(() => build(root), /html/i)
    writeFileSync(join(root, 'content/index.md'), '# Guides\n\n![image](https://example.com/a.png)\n')
    assert.throws(() => build(root), /shot/i)
  } finally { rmSync(root, { recursive: true, force: true }) }
})

function renderConnect(source) {
  const root = fixture()
  try {
    writeFileSync(join(root, 'content/connect.md'), source)
    build(root)
    return readFileSync(join(root, 'dist/docs/connect/index.html'), 'utf8')
  } finally { rmSync(root, { recursive: true, force: true }) }
}

test('gives each fenced block under one heading a unique code hook', () => {
  const page = renderConnect('# Connect\n\n## Step\n\n```text\none\n```\n\n```text\ntwo\n```\n\n![Guide](shot:connect)\n')
  const hooks = [...page.matchAll(/data-code-block="([^"]+)"/g)].map(match => match[1])
  assert.equal(hooks.length, 2)
  assert.equal(new Set(hooks).size, 2)
})

test('marks each screenshot link with its shot id', () => {
  const page = renderConnect('# Connect\n\n![Connection guide](shot:connect)\n')
  assert.equal([...page.matchAll(/<a class="docs-shot" data-shot="connect"/g)].length, 2)
})

test('wraps the Next list in a docs-next section', () => {
  const page = renderConnect('# Connect\n\n![Guide](shot:connect)\n\n## Next\n\n- [Connect](/docs/connect/)\n')
  assert.match(page, /<section id="docs-next">\s*<h2 id="next">Next<\/h2>\s*<ul>/)
})

test('rejects duplicate headings', () => {
  assert.throws(() => renderConnect('# Connect\n\n## Step\n\n## Step\n\n![Guide](shot:connect)\n'), /duplicate or empty heading/i)
})

test('escapes alt text', () => {
  const page = renderConnect('# Connect\n\n![Say "hi" <b>](shot:connect)\n')
  assert.match(page, /alt="Say &quot;hi&quot; &lt;b&gt;"/)
  assert.doesNotMatch(page, /alt="Say "hi"/)
})

test('rejects screenshot ids outside the slug pattern', () => {
  assert.throws(() => renderConnect('# Connect\n\n![Guide](shot:Bad_Slug)\n'), /invalid shot/i)
})

test('requires a page title', () => {
  assert.throws(() => renderConnect('Start here.\n\n![Guide](shot:connect)\n'), /missing title/i)
})

test('escapes script tags inside fenced code blocks', () => {
  const page = renderConnect('# Connect\n\n```html\n<script>alert(1)</script>\n```\n\n![Guide](shot:connect)\n')
  assert.match(page, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/)
  assert.doesNotMatch(page, /<script>alert/)
})
