import { useSyncExternalStore } from 'react'

export type ThemePreference = 'system' | 'dark' | 'light'
export type ResolvedTheme = 'dark' | 'light'
export const THEME_STORAGE_KEY = 'trace-theme'

const listeners = new Set<() => void>()
let currentPreference: ThemePreference = 'system'

function parseThemePreference(value: string | null): ThemePreference {
  return value === 'light' || value === 'dark' ? value : 'system'
}

export function readThemePreference(): ThemePreference {
  try {
    return parseThemePreference(localStorage.getItem(THEME_STORAGE_KEY))
  } catch {
    return 'system'
  }
}

export function resolveTheme(preference: ThemePreference, systemPrefersLight: boolean): ResolvedTheme {
  return preference === 'system' ? (systemPrefersLight ? 'light' : 'dark') : preference
}

function applyTheme(value: ThemePreference): void {
  if (value === 'system') delete document.documentElement.dataset.theme
  else document.documentElement.dataset.theme = value
}

export function setThemePreference(value: ThemePreference): void {
  currentPreference = value
  try {
    localStorage.setItem(THEME_STORAGE_KEY, value)
  } catch {
    // The preference still applies for this session when storage is unavailable.
  }
  applyTheme(value)
  listeners.forEach(listener => listener())
}

export function initTheme(): void {
  currentPreference = readThemePreference()
  applyTheme(currentPreference)
  listeners.forEach(listener => listener())
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  const media = window.matchMedia('(prefers-color-scheme: light)')
  media.addEventListener('change', listener)
  return () => {
    listeners.delete(listener)
    media.removeEventListener('change', listener)
  }
}

function getSnapshot(): string {
  return `${currentPreference}:${resolveTheme(currentPreference, window.matchMedia('(prefers-color-scheme: light)').matches)}`
}

export function useTheme(): { preference: ThemePreference; resolved: ResolvedTheme } {
  const snapshot = useSyncExternalStore(subscribe, getSnapshot, () => 'system:dark')
  const [preference, resolved] = snapshot.split(':') as [ThemePreference, ResolvedTheme]
  return { preference, resolved }
}
