const resets = new WeakMap()

document.addEventListener('click', async event => {
  const button = event.target.closest('.docs-copy')
  if (!button) return
  const block = button.closest('[data-code-block]')
  const status = block.querySelector('.docs-copy-status')
  clearTimeout(resets.get(button))
  try {
    await navigator.clipboard.writeText(block.querySelector('code').textContent)
    button.textContent = 'Copied'
  } catch {
    button.textContent = 'Select and copy manually'
  }
  status.textContent = button.textContent
  resets.set(button, setTimeout(() => {
    button.textContent = 'Copy'
    status.textContent = ''
  }, 3000))
})
