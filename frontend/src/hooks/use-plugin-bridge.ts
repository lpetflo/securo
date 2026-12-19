/**
 * Wiring between a plugin page's sandboxed iframe and Securo (ADR 0097).
 *
 * The hook builds the frame's srcdoc, answers the page's `hello` with the
 * context it needs (theme tokens, locale, privacy mode, role), keeps that
 * context updated, and serves each `request` the page sends: its own store,
 * its declared actions, allowlisted core reads, toasts and in-app navigation.
 * Every request is checked here against the installed manifest and the
 * member's role; the backend checks them again.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { useTranslation } from 'react-i18next'

import { useWorkspace } from '@/contexts/workspace-context'
import { usePrivacyMode } from '@/hooks/use-privacy-mode'
import { api, plugins as pluginsApi } from '@/lib/api'
import { extractApiError } from '@/lib/api-errors'
import {
  PLUGIN_SDK_MAJOR,
  buildPageSrcdoc,
  findPageAction,
  parsePluginMessage,
  readThemeSnapshot,
  type PluginBridgeContext,
  type PluginThemeSnapshot,
} from '@/lib/plugin-bridge'
import { apiRelativePath, bridgeApiPath, pluginCanRead } from '@/lib/plugin-scopes'
import type { PluginPageBundle } from '@/types'

function errorText(error: unknown): string {
  // An API error's JSON `detail` names the real problem ("The plugin action
  // failed: …"); axios's own message only says "Request failed with status
  // code 504", which tells the person nothing they can act on.
  try {
    const detail = extractApiError(error, '')
    if (detail) return detail
  } catch {
    // fall through to the plain message
  }
  if (error instanceof Error) return error.message
  return 'Request failed'
}

export function usePluginBridge(pluginId: string, bundle: PluginPageBundle) {
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const readyRef = useRef(false)
  const navigate = useNavigate()
  const { role, canWrite, canManage, current } = useWorkspace()
  const { privacyMode } = usePrivacyMode()
  const { i18n } = useTranslation()
  const lang = i18n.resolvedLanguage ?? i18n.language ?? 'en'
  const dir = i18n.dir(lang) === 'rtl' ? 'rtl' : 'ltr'

  const [height, setHeight] = useState(480)
  const [unsupported, setUnsupported] = useState(false)
  const [theme, setTheme] = useState<PluginThemeSnapshot>(() =>
    typeof document === 'undefined' ? { mode: 'light', tokens: {} } : readThemeSnapshot(document.documentElement),
  )

  // Theme, accent, radius and font are plain CSS variables (and the `dark`
  // class) on <html>, so watching its attributes catches every change.
  useEffect(() => {
    const root = document.documentElement
    const update = () => {
      const next = readThemeSnapshot(root)
      setTheme((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next))
    }
    update()
    const observer = new MutationObserver(update)
    observer.observe(root, { attributes: true, attributeFilter: ['class', 'style', 'lang', 'dir'] })
    return () => observer.disconnect()
  }, [])

  const context = useMemo<PluginBridgeContext>(
    () => ({
      sdkMajor: PLUGIN_SDK_MAJOR,
      page: { pluginId, pageKey: bundle.key },
      lang,
      dir,
      privacyMode,
      role,
      canWrite,
      canManage: Boolean(canManage),
      workspaceId: current?.id ?? null,
      theme,
    }),
    [pluginId, bundle.key, lang, dir, privacyMode, role, canWrite, canManage, current?.id, theme],
  )
  const contextRef = useRef(context)
  useEffect(() => {
    contextRef.current = context
  }, [context])

  const srcdoc = useMemo(() => buildPageSrcdoc(bundle), [bundle])

  useEffect(() => {
    readyRef.current = false

    const handleRequest = async (method: string, params: Record<string, unknown>): Promise<unknown> => {
      const ctx = contextRef.current
      const collection = params.collection
      const key = params.key
      const expectedVersion = typeof params.expected_version === 'number' ? params.expected_version : undefined
      switch (method) {
        case 'store.get': {
          if (typeof collection !== 'string' || typeof key !== 'string') {
            throw new Error('store.get needs collection and key')
          }
          return await pluginsApi.recordGet(pluginId, collection, key)
        }
        case 'store.list': {
          if (typeof collection !== 'string') throw new Error('store.list needs a collection')
          const prefix = typeof params.prefix === 'string' ? params.prefix : undefined
          const limit = typeof params.limit === 'number' ? Math.trunc(params.limit) : undefined
          return await pluginsApi.recordList(pluginId, collection, { prefix, limit })
        }
        case 'store.put': {
          if (!ctx.canWrite) throw new Error('This workspace is read-only')
          if (typeof collection !== 'string' || typeof key !== 'string' || !('data' in params)) {
            throw new Error('store.put needs collection, key and data')
          }
          return await pluginsApi.recordPut(pluginId, collection, key, {
            data: params.data,
            ...(expectedVersion !== undefined ? { expected_version: expectedVersion } : {}),
          })
        }
        case 'store.delete': {
          if (!ctx.canWrite) throw new Error('This workspace is read-only')
          if (typeof collection !== 'string' || typeof key !== 'string') {
            throw new Error('store.delete needs collection and key')
          }
          await pluginsApi.recordDelete(pluginId, collection, key, expectedVersion)
          return { deleted: true }
        }
        case 'action.call': {
          const action = findPageAction(bundle, params.name)
          if (!action) throw new Error('Unknown action')
          if (action.writes && !ctx.canWrite) throw new Error('This workspace is read-only')
          const args = params.args ?? {}
          if (typeof args !== 'object' || args === null || Array.isArray(args)) {
            throw new Error('Action arguments must be an object')
          }
          return await pluginsApi.runAction(pluginId, action.key, args as Record<string, unknown>)
        }
        case 'api.get': {
          const path = bridgeApiPath(params.path)
          if (!path) throw new Error('Not an API path')
          if (!pluginCanRead(bundle.scopes, path)) throw new Error("This page's permissions don't cover that read")
          const response = await api.get(apiRelativePath(path))
          return response.data
        }
        case 'navigate': {
          const to = params.to
          if (typeof to !== 'string' || !to.startsWith('/') || to.startsWith('//')) {
            throw new Error('Not an app path')
          }
          navigate(to)
          return null
        }
        default:
          throw new Error(`Unknown bridge method: ${method}`)
      }
    }

    const onMessage = (event: MessageEvent) => {
      const frame = iframeRef.current
      if (!frame || event.source !== frame.contentWindow) return
      const message = parsePluginMessage(event.data)
      if (!message) return
      const send = (payload: unknown) => frame.contentWindow?.postMessage(payload, '*')

      if (message.type === 'hello') {
        if (message.sdkMajor !== PLUGIN_SDK_MAJOR) {
          setUnsupported(true)
          send({ source: 'securo-host', type: 'unsupported', payload: { supported: PLUGIN_SDK_MAJOR } })
          return
        }
        readyRef.current = true
        send({ source: 'securo-host', type: 'init', payload: contextRef.current })
        return
      }
      if (message.type === 'toast') {
        if (message.kind === 'success') toast.success(message.message)
        else if (message.kind === 'error') toast.error(message.message)
        else toast(message.message)
        return
      }
      if (message.type === 'resize') {
        setHeight(message.height)
        return
      }
      void handleRequest(message.method, message.params).then(
        (result) => send({ source: 'securo-host', type: 'response', id: message.id, ok: true, result: result ?? null }),
        (error: unknown) =>
          send({
            source: 'securo-host',
            type: 'response',
            id: message.id,
            ok: false,
            error: { message: errorText(error) },
          }),
      )
    }

    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [pluginId, bundle, navigate])

  // Push context changes (theme flip, privacy mode, role, workspace) to the page.
  useEffect(() => {
    if (!readyRef.current) return
    iframeRef.current?.contentWindow?.postMessage({ source: 'securo-host', type: 'context', payload: context }, '*')
  }, [context])

  return { iframeRef, srcdoc, height, unsupported }
}
