"""Server-rendered OAuth pages, styled to match the account gate."""

from html import escape

PAGE_TOKENS: dict[str, str] = {
    "--color-editor": "light-dark(#ffffff, #1f1f1f)",
    "--color-panel": "light-dark(#f8f8f8, #181818)",
    "--color-widget": "light-dark(#ffffff, #202020)",
    "--color-hover": "light-dark(#ececec, #2a2d2e)",
    "--color-border": "light-dark(#e5e5e5, #2b2b2b)",
    "--color-border-strong": "light-dark(#cecece, #3c3c3c)",
    "--color-text": "light-dark(#3b3b3b, #cccccc)",
    "--color-text-strong": "light-dark(#1f1f1f, #ffffff)",
    "--color-text-secondary": "light-dark(#616161, #9d9d9d)",
    "--color-accent": "light-dark(#005fb8, #0078d4)",
    "--color-accent-hover": "light-dark(#0258a8, #026ec1)",
    "--color-on-accent": "#ffffff",
    "--color-focus": "light-dark(#005fb8, #3794ff)",
    "--color-error": "light-dark(#a8270d, #f48771)",
    "--space-2": "8px",
    "--space-3": "12px",
    "--space-4": "16px",
    "--space-5": "24px",
    "--radius-control": "4px",
    "--radius-pane": "8px",
    "--h-control": "28px",
    "--h-touch": "44px",
    "--text-sm": "12px",
    "--text-base": "13px",
    "--text-lg": "16px",
    "--font-ui": "'Droid Sans', system-ui, -apple-system, 'Segoe UI', sans-serif",
    "--font-mono": "'Fira Code', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
}

_TOKENS = "; ".join(f"{name}: {value}" for name, value in PAGE_TOKENS.items())

_STYLE = """
/* apps/web/src/styles/fonts.css */
@font-face { font-family: 'Droid Sans'; font-style: normal; font-weight: 400; font-display: swap; src: url('/fonts/DroidSans.ttf') format('truetype'); }
@font-face { font-family: 'Droid Sans'; font-style: normal; font-weight: 700; font-display: swap; src: url('/fonts/DroidSans-Bold.ttf') format('truetype'); }
@font-face { font-family: 'Fira Code'; font-style: normal; font-weight: 400; font-display: swap; src: url('/fonts/fira-code-latin-ext-400-normal.woff2') format('woff2'); unicode-range: U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF; }
@font-face { font-family: 'Fira Code'; font-style: normal; font-weight: 400; font-display: swap; src: url('/fonts/fira-code-latin-400-normal.woff2') format('woff2'); unicode-range: U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD; }
/* apps/web/src/styles/base.css */
* { box-sizing: border-box; }
body { margin: 0; font-family: var(--font-ui); font-size: var(--text-base); color: var(--color-text); background: var(--color-editor); }
p, dl, dd, h2 { margin: 0; }
button { font: inherit; border: 0; cursor: pointer; }
:focus-visible { outline: 2px solid var(--color-focus); outline-offset: -2px; }
.btn[data-variant='primary']:focus-visible { outline-offset: 2px; }
.mono { font-family: var(--font-mono); font-variant-ligatures: none; font-size: .95em; }
/* apps/web/src/accounts/AccountGate.css */
.account-gate { display: grid; place-items: center; min-height: 100dvh; padding: var(--space-4); background: var(--color-editor); }
.account-card { width: min(100%, 400px); display: grid; gap: var(--space-3); padding: var(--space-5); background: var(--color-panel); border: 1px solid var(--color-border); border-radius: var(--radius-pane); }
.account-brand { display: flex; align-items: center; gap: var(--space-2); color: var(--color-text-strong); font-weight: 700; }
.account-hint { color: var(--color-text-secondary); font-size: var(--text-sm); }
/* apps/web/src/styles/primitives.css */
.btn { display: inline-flex; align-items: center; justify-content: center; gap: var(--space-2); height: var(--h-control); border-radius: var(--radius-control); padding: 0 var(--space-3); white-space: nowrap; color: inherit; text-decoration: none; }
.btn[data-variant='primary'] { background: var(--color-accent); color: var(--color-on-accent); font-weight: 400; }
.btn[data-variant='primary']:hover:not(:disabled, [aria-disabled='true']) { background: var(--color-accent-hover); }
.btn[data-variant='secondary'] { background: var(--color-widget); border: 1px solid var(--color-border-strong); }
.btn[data-variant='secondary']:hover:not(:disabled, [aria-disabled='true']) { background: var(--color-hover); }
.page-title { font-size: var(--text-lg); font-weight: 700; color: var(--color-text-strong); overflow-wrap: anywhere; }
.page-subtitle { color: var(--color-text-secondary); }
.kv { display: grid; grid-template-columns: minmax(max-content, 78px) minmax(0, 1fr); gap: var(--space-2) var(--space-3); }
.kv dt { color: var(--color-text-secondary); }
.kv dd { margin: 0; overflow-wrap: anywhere; }
/* OAuth page adaptations */
.account-card { grid-template-columns: minmax(0, 1fr); overflow-wrap: anywhere; }
.consent-actions { display: grid; grid-template-columns: 1fr 1fr; gap: var(--space-2); }
.banner { background: color-mix(in srgb, var(--color-error) 14%, var(--color-editor)); border-radius: var(--radius-control); padding: var(--space-2) var(--space-3); color: var(--color-text); overflow-wrap: anywhere; }
@media (pointer: coarse) { .btn { min-height: var(--h-touch); } }
"""

# Same geometry as apps/web/src/LogoMark.tsx (shaded finish); colours are currentColor or mask luminance.
_LOGO_MARK_SVG = (
    '<svg class="logo-mark" width="24" height="24" viewBox="0 0 24 24" fill="currentColor"'
    ' aria-hidden="true" focusable="false">'
    "<defs>"
    '<mask id="logo-mark-top" maskUnits="userSpaceOnUse" x="0" y="0" width="24" height="24">'
    '<path fill="white" d="M0 0H24V24H0Z"/>'
    '<path d="M3.5 7H20.5M12 7V26" transform="matrix(.39583 .22917 -.39583 .22917 12 1.2)"'
    ' fill="none" stroke="black" stroke-width="4.4"/>'
    "</mask>"
    '<mask id="logo-mark-left" maskUnits="userSpaceOnUse" x="0" y="0" width="24" height="24">'
    '<path fill="white" d="M0 0H24V24H0Z"/>'
    '<g transform="matrix(.375 .21667 0 .375 2.5 8.3)">'
    '<path d="M11.6 -3V9" stroke="black" stroke-width="4.4"/>'
    '<circle cx="11.6" cy="13" r="5.4" fill="black"/>'
    '<circle cx="11.6" cy="13" r="2.1" fill="white"/>'
    "</g>"
    "</mask>"
    "</defs>"
    '<path mask="url(#logo-mark-top)" d="M12 1.2L21.5 6.7L12 12.2L2.5 6.7Z"/>'
    '<path mask="url(#logo-mark-left)" fill-opacity=".72" d="M2.5 8.1L11.4 13.25V22.8L2.5 17.65Z"/>'
    '<path fill-opacity=".45" d="M21.5 8.1L12.6 13.25V22.8L21.5 17.65Z"/>'
    "</svg>"
)
_BRAND_HTML = f'<p class="account-brand">{_LOGO_MARK_SVG}Trace</p>'


def _document(title: str, body_html: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title, quote=True)}</title>"
        f"<style>:root{{color-scheme:light dark; {_TOKENS};}}{_STYLE}</style>"
        f'</head><body><main id="oauth-gate" class="account-gate">{body_html}</main></body></html>'
    )


def consent_page(client_name: str, host: str, loopback: bool, signed_in_as: str | None, token: str) -> str:
    client = escape(client_name, quote=True)
    signed_in = (
        f'<p id="oauth-signed-in" class="page-subtitle">Signed in as {escape(signed_in_as, quote=True)}</p>'
        if signed_in_as else ""
    )
    location = " on this computer" if loopback else ""
    content = (
        '<section id="oauth-consent" class="account-card" aria-labelledby="oauth-title">'
        f"{_BRAND_HTML}"
        f'<h2 id="oauth-title" class="page-title">Allow {client} to use your Trace account?</h2>'
        f"{signed_in}"
        '<dl id="oauth-details" class="kv">'
        '<dt>Access</dt><dd>Read and change every project you can open, and your system notes, as you</dd>'
        f'<dt>Returns to</dt><dd><span class="mono">{escape(host, quote=True)}</span>{location}</dd></dl>'
        '<p id="oauth-caution" class="account-hint">Trace doesn\'t verify the name an application reports. '
        f'Allow only if you just started connecting {client}. '
        'You can disconnect it later in Account, under Connected MCP clients.</p>'
        '<form id="oauth-consent-form" class="consent-actions" method="post" action="/authorize">'
        f'<input id="oauth-consent-token" type="hidden" name="consent" value="{escape(token, quote=True)}">'
        '<button id="oauth-deny" class="btn" data-variant="secondary" type="submit" name="decision" value="deny">Deny</button>'
        '<button id="oauth-allow" class="btn" data-variant="primary" type="submit" name="decision" value="allow">Allow</button>'
        '</form></section>'
    )
    return _document("Allow access to Trace", content)


def error_page(message: str, detail: str | None = None) -> str:
    detail_line = (
        f'<p id="oauth-error-detail" class="account-hint">Details: <span class="mono">{escape(detail, quote=True)}</span></p>'
        if detail else ""
    )
    content = (
        '<section id="oauth-error" class="account-card" aria-labelledby="oauth-error-title">'
        f"{_BRAND_HTML}"
        '<h2 id="oauth-error-title" class="page-title">Couldn\'t connect the application</h2>'
        '<div id="oauth-error-message" class="banner" data-tone="error" role="alert">'
        f'<strong>Error</strong> <span>{escape(message, quote=True)}</span></div>'
        f"{detail_line}"
        '<p class="account-hint">Close this tab and start connecting again from the application.</p>'
        '</section>'
    )
    return _document("Couldn't connect to Trace", content)
