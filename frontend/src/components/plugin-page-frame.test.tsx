import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'

import { PluginPageFrame } from '@/components/plugin-page-frame'
import { renderWithProviders } from '@/test/utils'
import type { PluginPageBundle } from '@/types'

const workspace = vi.hoisted(() => ({
  state: { role: 'owner', canWrite: true, canManage: true, current: { id: 'ws-1' } },
}))
vi.mock('@/contexts/workspace-context', () => ({ useWorkspace: () => workspace.state }))

const api = vi.hoisted(() => ({
  get: vi.fn(),
  plugins: {
    recordGet: vi.fn(),
    recordList: vi.fn(),
    recordPut: vi.fn(),
    recordDelete: vi.fn(),
    runAction: vi.fn(),
  },
}))
vi.mock('@/lib/api', () => ({ api: { get: api.get }, plugins: api.plugins }))

vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }) }))

const BUNDLE: PluginPageBundle = {
  key: 'home',
  title: { en: 'Test page' },
  description: null,
  js: 'console.log("bundle")',
  css: 'body{}',
  script_sha256: 'SCRIPT=',
  style_sha256: 'STYLE=',
  sdk_major: 1,
  scopes: ['transactions:read'],
  actions: [
    { key: 'ping', name: null, description: null, writes: false },
    { key: 'save', name: null, description: null, writes: true },
  ],
}

function send(frame: HTMLIFrameElement, data: unknown) {
  window.dispatchEvent(new MessageEvent('message', { data, source: frame.contentWindow }))
}

describe('PluginPageFrame', () => {
  beforeEach(() => {
    workspace.state = { role: 'owner', canWrite: true, canManage: true, current: { id: 'ws-1' } }
    api.get.mockReset()
    api.plugins.recordList.mockReset()
    api.plugins.runAction.mockReset()
  })

  it('mounts the bundle in a scripts-only sandbox with a hashed CSP', () => {
    renderWithProviders(<PluginPageFrame pluginId="acme/demo" bundle={BUNDLE} title="Test page" />)
    const frame = screen.getByTitle('Test page') as HTMLIFrameElement
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts')
    expect(frame.getAttribute('sandbox')).not.toContain('allow-same-origin')
    expect(frame.srcdoc).toContain("script-src 'sha256-SCRIPT='")
    expect(frame.srcdoc).toContain("style-src 'sha256-STYLE='")
    expect(frame.srcdoc).toContain("connect-src 'none'")
    expect(frame.srcdoc).toContain('console.log("bundle")')
  })

  it('hands context to the page and serves its store, action and allowlisted reads', async () => {
    renderWithProviders(<PluginPageFrame pluginId="acme/demo" bundle={BUNDLE} title="Test page" />)
    const frame = screen.getByTitle('Test page') as HTMLIFrameElement
    const post = vi.spyOn(frame.contentWindow!, 'postMessage')

    send(frame, { source: 'securo-plugin', type: 'hello', sdkMajor: 1 })
    await waitFor(() => expect(post).toHaveBeenCalled())
    const init = post.mock.calls.find(([message]) => message.type === 'init')?.[0]
    expect(init).toMatchObject({
      source: 'securo-host',
      type: 'init',
      payload: {
        sdkMajor: 1,
        page: { pluginId: 'acme/demo', pageKey: 'home' },
        lang: 'en',
        role: 'owner',
        canWrite: true,
        workspaceId: 'ws-1',
      },
    })

    api.plugins.recordList.mockResolvedValue([{ collection: 'notes', key: 'a', data: { text: 'hi' }, version: 1 }])
    send(frame, { source: 'securo-plugin', type: 'request', id: 'r1', method: 'store.list', params: { collection: 'notes' } })
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'response', id: 'r1', ok: true, result: [expect.objectContaining({ key: 'a' })] }),
        '*',
      ),
    )

    api.plugins.runAction.mockResolvedValue({ pong: true })
    send(frame, {
      source: 'securo-plugin', type: 'request', id: 'r2', method: 'action.call', params: { name: 'ping', args: { v: 1 } },
    })
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'response', id: 'r2', ok: true, result: { pong: true } }),
        '*',
      ),
    )
    expect(api.plugins.runAction).toHaveBeenCalledWith('acme/demo', 'ping', { v: 1 })

    api.get.mockResolvedValue({ data: [{ id: 't1' }] })
    send(frame, { source: 'securo-plugin', type: 'request', id: 'r3', method: 'api.get', params: { path: '/api/transactions?page=2' } })
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'response', id: 'r3', ok: true, result: [{ id: 't1' }] }),
        '*',
      ),
    )
    expect(api.get).toHaveBeenCalledWith('/transactions?page=2')

    // A read the manifest's scopes don't cover never reaches the API.
    api.get.mockClear()
    send(frame, { source: 'securo-plugin', type: 'request', id: 'r4', method: 'api.get', params: { path: '/api/payees' } })
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'response', id: 'r4', ok: false, error: expect.objectContaining({ message: expect.any(String) }) }),
        '*',
      ),
    )
    expect(api.get).not.toHaveBeenCalled()

    // Resizing the frame is clamped and applied.
    send(frame, { source: 'securo-plugin', type: 'resize', height: 900 })
    await waitFor(() => expect(frame.style.height).toBe('900px'))
  })

  it('refuses writes for a viewer and ignores messages from other windows', async () => {
    workspace.state = { role: 'viewer', canWrite: false, canManage: false, current: { id: 'ws-1' } }
    renderWithProviders(<PluginPageFrame pluginId="acme/demo" bundle={BUNDLE} title="Test page" />)
    const frame = screen.getByTitle('Test page') as HTMLIFrameElement
    const post = vi.spyOn(frame.contentWindow!, 'postMessage')
    send(frame, { source: 'securo-plugin', type: 'hello', sdkMajor: 1 })

    send(frame, {
      source: 'securo-plugin', type: 'request', id: 'r1', method: 'action.call', params: { name: 'save', args: {} },
    })
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'response', id: 'r1', ok: false }),
        '*',
      ),
    )
    expect(api.plugins.runAction).not.toHaveBeenCalled()

    // A message whose source isn't this frame is ignored.
    window.dispatchEvent(new MessageEvent('message', { data: { source: 'securo-plugin', type: 'resize', height: 999 }, source: window }))
    expect(frame.style.height).toBe('480px')
  })

  it('forwards the API detail of a failed action instead of the bare status code', async () => {
    renderWithProviders(<PluginPageFrame pluginId="acme/demo" bundle={BUNDLE} title="Test page" />)
    const frame = screen.getByTitle('Test page') as HTMLIFrameElement
    const post = vi.spyOn(frame.contentWindow!, 'postMessage')
    api.plugins.runAction.mockRejectedValue({
      isAxiosError: true,
      message: 'Request failed with status code 504',
      response: { status: 504, data: { detail: 'The plugin action failed: timed out after 600s' } },
    })
    send(frame, { source: 'securo-plugin', type: 'hello', sdkMajor: 1 })
    send(frame, {
      source: 'securo-plugin', type: 'request', id: 'r1', method: 'action.call', params: { name: 'ping', args: {} },
    })
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({
          type: 'response',
          id: 'r1',
          ok: false,
          error: { message: 'The plugin action failed: timed out after 600s' },
        }),
        '*',
      ),
    )
  })

  it('refuses a page built for another bridge major', async () => {
    renderWithProviders(<PluginPageFrame pluginId="acme/demo" bundle={BUNDLE} title="Test page" />)
    const frame = screen.getByTitle('Test page') as HTMLIFrameElement
    send(frame, { source: 'securo-plugin', type: 'hello', sdkMajor: 2 })
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
  })
})
