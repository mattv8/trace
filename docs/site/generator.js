import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Marked } from 'marked'

const site = dirname(fileURLToPath(import.meta.url))
const publicAssets = join(site, '../../apps/web/public')
const withoutShot = new Set(['index', 'scope', 'prompts', 'hosting'])
const escape = text => String(text).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')
const urlOf = slug => slug === 'index' ? '/docs/' : `/docs/${slug}/`

function validateLink(href, pages) {
  if (/^https?:\/\//.test(href)) return
  if (href === '/docs/' || /^\/docs\/[a-z0-9-]+\/$/.test(href)) {
    const slug = href === '/docs/' ? 'index' : href.split('/')[2]
    if (pages.has(slug)) return
  }
  throw new Error(`Invalid link: ${href}`)
}

function renderPage({ source, slug, pages, root, assets }) {
  let shots = 0
  let section = slug
  const headings = new Set()
  const parser = new Marked({
    renderer: {
      html() { throw new Error(`Raw HTML is not allowed in ${slug}`) },
      link({ href, tokens }) {
        validateLink(href, pages)
        return `<a href="${escape(href)}">${this.parser.parseInline(tokens)}</a>`
      },
      image({ href, text }) {
        if (!text.trim()) throw new Error(`Screenshot alt is required in ${slug}`)
        if (!/^shot:[a-z0-9-]+$/.test(href)) throw new Error(`Invalid shot: ${href}`)
        const id = href.slice(5)
        for (const mode of ['light', 'dark']) {
          const filename = `${id}-${mode}.webp`
          const path = join(root, 'shots', filename)
          if (!existsSync(path)) throw new Error(`Missing shot: ${filename}`)
          cpSync(path, join(assets, filename))
        }
        shots++
        return ['light', 'dark'].map(mode => `
          <a class="docs-shot" data-mode="${mode}" href="/docs/assets/${id}-${mode}.webp" aria-label="Open full-size: ${escape(text)}">
            <img src="/docs/assets/${id}-${mode}.webp" alt="${escape(text)}" width="1700" height="1038" loading="lazy">
          </a>`).join('')
      },
      heading({ text, depth, tokens }) {
        const id = text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')
        if (!id || headings.has(id)) throw new Error(`Duplicate or empty heading in ${slug}: ${text}`)
        headings.add(id)
        section = id
        const content = this.parser.parseInline(tokens)
        const step = depth === 2 && content.match(/^(\d+)\.\s+(.+)$/)
        const body = step ? `<span class="docs-step-number">${step[1]}</span> ${step[2]}` : content
        return `<h${depth} id="${id}"${step ? ' class="docs-step-title"' : ''}>${body}</h${depth}>\n`
      },
      code({ text }) {
        return `<div class="docs-code" data-code-block="${section}">
          <button type="button" class="docs-copy">Copy</button>
          <span class="docs-copy-status" role="status"></span>
          <pre><code>${escape(text)}</code></pre>
        </div>\n`
      }
    }
  })
  if (!/^# [^\n]+\n/.test(source)) throw new Error(`Missing title in ${slug}`)
  const html = parser.parse(source)
  if (!withoutShot.has(slug) && !shots) throw new Error(`Missing shot in ${slug}`)
  return html.replace(/(<h2 id="next">Next<\/h2>\s*)(<ul>[\s\S]*?<\/ul>)/, '<section id="docs-next">$1$2</section>')
}

export function build(root) {
  const nav = JSON.parse(readFileSync(join(root, 'nav.json'), 'utf8'))
  if (!nav || typeof nav !== 'object' || Array.isArray(nav) ||
      !Object.values(nav).every(items => Array.isArray(items) && items.length)) throw new Error('Invalid navigation')
  const slugs = Object.values(nav).flat()
  if (!slugs.every(slug => typeof slug === 'string' && slug !== 'index' && slug !== 'assets' &&
      /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)) ||
      new Set(slugs).size !== slugs.length) throw new Error('Invalid navigation')
  const pages = new Set(['index', ...slugs])
  const sources = Object.fromEntries([...pages].map(slug => [slug, readFileSync(join(root, 'content', `${slug}.md`), 'utf8')]))
  const titles = Object.fromEntries(Object.entries(sources).map(([slug, source]) => [slug, source.match(/^# ([^\n]+)/)?.[1] ?? slug]))
  const output = join(root, 'dist', 'docs')
  rmSync(join(root, 'dist'), { recursive: true, force: true })
  const assets = join(output, 'assets')
  mkdirSync(assets, { recursive: true })
  for (const asset of ['docs.css', 'docs.js']) cpSync(join(site, asset), join(assets, asset))
  cpSync(join(publicAssets, 'favicon.svg'), join(assets, 'favicon.svg'))
  for (const font of ['DroidSans.ttf', 'DroidSans-Bold.ttf', 'DroidSans-LICENSE.txt',
    'fira-code-latin-400-normal.woff2', 'FiraCode-LICENSE.txt']) {
    cpSync(join(publicAssets, 'fonts', font), join(assets, font))
  }
  for (const slug of pages) {
    const article = renderPage({ source: sources[slug], slug, pages, root, assets })
    const navigation = variant => Object.entries(nav).map(([group, items]) => {
      const links = items.map(item =>
        `<li><a href="${urlOf(item)}"${item === slug ? ' aria-current="page"' : ''}>${escape(titles[item])}</a></li>`
      ).join('\n')
      const groupId = `${variant}-${items[0]}`
      return `<section data-nav-group="${groupId}" aria-labelledby="${groupId}">
        <strong id="${groupId}">${escape(group)}</strong>
        <ul>${links}</ul>
      </section>`
    }).join('\n')
    const page = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'">
  <title>${escape(titles[slug])} — Trace guides</title>
  <link rel="icon" href="/docs/assets/favicon.svg" type="image/svg+xml">
  <link rel="stylesheet" href="/docs/assets/docs.css">
  <script src="/docs/assets/docs.js" defer></script>
</head>
<body>
  <a id="docs-skip-link" href="#docs-main">Skip to content</a>
  <header id="site-header">
    <a id="brand-home" href="/docs/"><img src="/docs/assets/favicon.svg" width="24" height="24" alt=""> Trace <span>Guides</span></a>
  </header>
  <div id="docs-layout">
    <nav id="docs-nav" aria-label="Guides">${navigation('desktop')}</nav>
    <details id="docs-nav-mobile">
      <summary>Guides</summary>
      <nav id="docs-nav-mobile-list" aria-label="Guides">${navigation('mobile')}</nav>
    </details>
    <main id="docs-main"><article id="docs-article">${article}</article></main>
  </div>
</body>
</html>`
    const dir = slug === 'index' ? output : join(output, slug)
    mkdirSync(dir, { recursive: true })
    writeFileSync(join(dir, 'index.html'), page)
  }
}
