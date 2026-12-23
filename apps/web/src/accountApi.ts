export interface User {
  id: string
  email: string
  display_name: string
  site_role: 'admin' | 'member'
  status: 'active' | 'disabled'
  last_login_at: number | null
  github_login?: string | null
  has_password?: boolean
}

export function startGithub(intent: 'login' | 'link' | 'verify', options: { password?: string; authorize?: string } = {}) {
  return request<{ url: string }>('/api/auth/github/start', 'POST', { intent, ...options })
}

export function unlinkGithub(password: string) {
  return request<Record<string, never>>('/api/auth/github/unlink', 'POST', { password })
}

export function removeGithubPassword(password: string) {
  return request<Record<string, never>>('/api/auth/github/remove-password', 'POST', { password })
}

export function setGithubPassword(password: string) {
  return request<Record<string, never>>('/api/auth/github/set-password', 'POST', { password })
}

export class RequestError extends Error {
  constructor(message: string, public resetStatus: 'expired' | 'invalid' | null = null) {
    super(message)
  }
}

export async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const mutation = !['GET', 'HEAD'].includes(method.toUpperCase())
  const headers: Record<string, string> = {}
  if (mutation) headers['X-Trace-Request'] = '1'
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch(path, {
    method, headers, credentials: 'same-origin', signal,
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })
  if (!response.ok) {
    const publicAuth = ['/api/auth/me', '/api/auth/login', '/api/auth/accept', '/api/auth/reset', '/api/auth/reset-status', '/api/auth/forgot-password']
    const publicGithubLogin = path === '/api/auth/github/start' && typeof body === 'object' && body !== null && 'intent' in body && body.intent === 'login'
    if (response.status === 401 && !publicAuth.includes(path) && !publicGithubLogin && typeof window !== 'undefined') {
      window.dispatchEvent(new Event('trace:unauthorized'))
    }
    const error = await response.json().catch(() => null) as { detail?: unknown } | null
    const resetStatus = path === '/api/auth/reset' && response.status === 400 ? response.headers.get('X-Trace-Reset-Status') : null
    throw new RequestError(
      typeof error?.detail === 'string' ? error.detail : response.statusText || 'Request failed',
      resetStatus === 'expired' || resetStatus === 'invalid' ? resetStatus : null,
    )
  }
  return response.json() as Promise<T>
}
