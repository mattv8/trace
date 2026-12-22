export interface User {
  id: string
  email: string
  display_name: string
  site_role: 'admin' | 'member'
  status: 'active' | 'disabled'
  last_login_at: number | null
}

export async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const mutation = !['GET', 'HEAD'].includes(method.toUpperCase())
  const headers: Record<string, string> = {}
  if (mutation) headers['X-Trace-Request'] = '1'
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch(path, {
    method, headers, credentials: 'same-origin',
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })
  if (!response.ok) {
    const publicAuth = ['/api/auth/me', '/api/auth/login', '/api/auth/accept', '/api/auth/reset', '/api/auth/forgot-password']
    if (response.status === 401 && !publicAuth.includes(path) && typeof window !== 'undefined') {
      window.dispatchEvent(new Event('trace:unauthorized'))
    }
    const error = await response.json().catch(() => null) as { detail?: unknown } | null
    throw new Error(typeof error?.detail === 'string' ? error.detail : response.statusText || 'Request failed')
  }
  return response.json() as Promise<T>
}
