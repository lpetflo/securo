/**
 * Which workspace reads a plugin page may make through the host bridge
 * (ADR 0097). The page runs in an opaque origin and never holds the user's
 * token: it asks the host for a path and the host calls Securo with its own
 * session, only when the installed manifest's declared scopes cover it.
 *
 * Mirrors the read side of `backend/app/core/access_token_scopes.py`.
 */
const READ_RESOURCES: ReadonlyArray<readonly [prefix: string, resource: string]> = [
  ['/api/accounts', 'accounts'],
  ['/api/connections', 'connections'],
  ['/api/transactions', 'transactions'],
  ['/api/mortgage-payments', 'transactions'],
  ['/api/import-logs', 'transactions'],
  ['/api/reconciliation', 'transactions'],
  ['/api/categories', 'categories'],
  ['/api/category-groups', 'categories'],
  ['/api/payees', 'payees'],
  ['/api/rules', 'rules'],
  ['/api/budgets', 'budgets'],
  ['/api/goals', 'goals'],
  ['/api/recurring-transactions', 'recurring'],
  ['/api/assets', 'assets'],
  ['/api/asset-groups', 'assets'],
  ['/api/price-history', 'assets'],
  ['/api/reports', 'reports'],
  ['/api/dashboard', 'reports'],
  ['/api/invoices', 'invoices'],
  ['/api/invoice-schedules', 'invoices'],
  // The plugin AI agent list and completions live under this prefix.
  ['/api/plugin-ai', 'ai'],
]

/** Reference data any token may read, whatever its scopes. */
const OPEN_READS: readonly string[] = ['/api/currencies', '/api/timezones']

function matches(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`)
}

/**
 * The API path of a bridge `api.get` request, or null when it isn't a safe
 * same-origin API path (absolute URLs, protocol-relative, `..`, control chars).
 */
export function bridgeApiPath(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  if (!raw.startsWith('/api/') || raw.startsWith('//')) return null
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i)
    if (code < 0x20 || code === 0x7f || raw[i] === '\\') return null
  }
  const end = raw.search(/[?#]/)
  const path = end === -1 ? raw : raw.slice(0, end)
  if (path.split('/').some((part) => part === '..' || part === '.')) return null
  return raw
}

/** The API-relative path for the shared axios client (baseURL `/api`). */
export function apiRelativePath(path: string): string {
  return path.slice(4) || '/'
}

/** Whether the plugin's declared scopes let its page read `rawPath` with `api.get`. */
export function pluginCanRead(scopes: readonly string[], rawPath: unknown): boolean {
  const path = bridgeApiPath(rawPath)
  if (!path) return false
  const pathname = path.split(/[?#]/, 1)[0]
  if (OPEN_READS.some((prefix) => matches(pathname, prefix))) return true
  let best: { length: number; resource: string } | null = null
  for (const [prefix, resource] of READ_RESOURCES) {
    if (matches(pathname, prefix) && (best === null || prefix.length > best.length)) {
      best = { length: prefix.length, resource }
    }
  }
  if (best === null) return false
  return scopes.includes(`${best.resource}:read`) || scopes.includes(`${best.resource}:write`)
}
