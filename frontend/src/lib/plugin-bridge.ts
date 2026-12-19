/**
 * The host side of a plugin page's bridge (ADR 0097, from issue #2113).
 *
 * A page bundle runs in `<iframe sandbox="allow-scripts">` with no
 * `allow-same-origin`: its origin is opaque, it has no cookies, no storage
 * and no token. The frame document's CSP allows only the bundle's own inline
 * script and stylesheet (by hash) and blocks every network request. Anything
 * the page needs from Securo travels as `postMessage` requests to this host,
 * which checks each one and calls the API with the signed-in session.
 */
import type { PluginPageBundle } from '@/types'

/** The bridge protocol major this host speaks. */
export const PLUGIN_SDK_MAJOR = 1

/** The largest height a page may ask the host to give its frame, in px. */
export const MIN_FRAME_HEIGHT = 320
export const MAX_FRAME_HEIGHT = 8000

/** The CSS custom properties a page receives as its theme. */
export const PLUGIN_THEME_TOKENS = [
  '--background',
  '--foreground',
  '--card',
  '--card-foreground',
  '--popover',
  '--popover-foreground',
  '--primary',
  '--primary-foreground',
  '--secondary',
  '--secondary-foreground',
  '--muted',
  '--muted-foreground',
  '--accent',
  '--accent-foreground',
  '--destructive',
  '--destructive-foreground',
  '--border',
  '--input',
  '--ring',
  '--radius',
  '--app-font',
  '--chart-1',
  '--chart-2',
  '--chart-3',
  '--chart-4',
  '--chart-5',
  '--chart-6',
  '--chart-7',
  '--chart-8',
  '--chart-9',
  '--chart-10',
  '--chart-11',
  '--chart-12',
  '--chart-muted',
  '--chart-income',
  '--chart-expense',
] as const

export interface PluginThemeSnapshot {
  mode: 'light' | 'dark'
  tokens: Record<string, string>
}

/** What the host tells the page about its surroundings, and keeps it posted on. */
export interface PluginBridgeContext {
  sdkMajor: number
  page: { pluginId: string; pageKey: string }
  lang: string
  dir: 'ltr' | 'rtl'
  privacyMode: boolean
  role: string | null
  canWrite: boolean
  canManage: boolean
  workspaceId: string | null
  theme: PluginThemeSnapshot
}

export type PluginToHostMessage =
  | { type: 'hello'; sdkMajor: number }
  | { type: 'request'; id: string; method: string; params: Record<string, unknown> }
  | { type: 'toast'; message: string; kind: 'info' | 'success' | 'error' }
  | { type: 'resize'; height: number }

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** A message from the frame, checked to the bridge's shape; null for anything else. */
export function parsePluginMessage(data: unknown): PluginToHostMessage | null {
  if (!isRecord(data) || data.source !== 'securo-plugin') return null
  switch (data.type) {
    case 'hello': {
      const sdkMajor = data.sdkMajor
      if (typeof sdkMajor !== 'number' || !Number.isInteger(sdkMajor)) return null
      return { type: 'hello', sdkMajor }
    }
    case 'request': {
      if (typeof data.id !== 'string' || !data.id || data.id.length > 64) return null
      if (typeof data.method !== 'string' || !data.method || data.method.length > 64) return null
      const params = data.params ?? {}
      if (!isRecord(params)) return null
      return { type: 'request', id: data.id, method: data.method, params }
    }
    case 'toast': {
      if (typeof data.message !== 'string' || !data.message) return null
      const kind = data.kind === 'success' || data.kind === 'error' ? data.kind : 'info'
      return { type: 'toast', message: data.message.slice(0, 500), kind }
    }
    case 'resize': {
      if (typeof data.height !== 'number' || !Number.isFinite(data.height)) return null
      const height = Math.round(Math.min(Math.max(data.height, MIN_FRAME_HEIGHT), MAX_FRAME_HEIGHT))
      return { type: 'resize', height }
    }
    default:
      return null
  }
}

/** The active theme's tokens, read from the document's resolved CSS variables. */
export function readThemeSnapshot(root: Element): PluginThemeSnapshot {
  const style = getComputedStyle(root)
  const tokens: Record<string, string> = {}
  for (const name of PLUGIN_THEME_TOKENS) {
    tokens[name] = style.getPropertyValue(name).trim()
  }
  return { mode: root.classList.contains('dark') ? 'dark' : 'light', tokens }
}

/**
 * The frame's document: CSP first, then the optional stylesheet and the
 * bundle, both inline and allowed by the base64 SHA-256 of exactly the text
 * embedded. Nothing else may load or run.
 */
export function buildPageSrcdoc(bundle: Pick<PluginPageBundle, 'js' | 'css' | 'script_sha256' | 'style_sha256'>): string {
  const csp = [
    "default-src 'none'",
    `script-src 'sha256-${bundle.script_sha256}'`,
    bundle.css && bundle.style_sha256 ? `style-src 'sha256-${bundle.style_sha256}'` : "style-src 'none'",
    'img-src data:',
    "font-src 'none'",
    "connect-src 'none'",
    "media-src 'none'",
    "object-src 'none'",
    "frame-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
  ].join('; ')
  const style = bundle.css ? `<style>${bundle.css}</style>` : ''
  return (
    '<!doctype html><html><head><meta charset="utf-8">' +
    `<meta http-equiv="Content-Security-Policy" content="${csp}">` +
    `${style}</head><body><div id="root"></div><script>${bundle.js}</script></body></html>`
  )
}

/** Whether an action name may be called by the page of this installed plugin. */
export function findPageAction(bundle: Pick<PluginPageBundle, 'actions'>, name: unknown) {
  if (typeof name !== 'string') return null
  return bundle.actions.find((action) => action.key === name) ?? null
}
