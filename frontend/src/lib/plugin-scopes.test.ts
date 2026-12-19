import { describe, expect, it } from 'vitest'

import { apiRelativePath, bridgeApiPath, pluginCanRead } from './plugin-scopes'

describe('plugin bridge reads', () => {
  it('allows reads the declared scopes cover (write includes read)', () => {
    expect(pluginCanRead(['transactions:read'], '/api/transactions?page=1')).toBe(true)
    expect(pluginCanRead(['categories:write'], '/api/category-groups')).toBe(true)
    expect(pluginCanRead(['ai:write'], '/api/plugin-ai/agents')).toBe(true)
    expect(pluginCanRead([], '/api/currencies')).toBe(true)
  })

  it('refuses reads without a scope and routes outside the map', () => {
    expect(pluginCanRead(['transactions:read'], '/api/payees')).toBe(false)
    expect(pluginCanRead(['ai:read'], '/api/plugin-ai/complete')).toBe(true)
    expect(pluginCanRead(['transactions:write'], '/api/transactions/x/extra')).toBe(true)
    // Plugin management, agents, store and account routes are never opened by api.get.
    expect(pluginCanRead(['transactions:write'], '/api/plugins/acme/app/records/notes')).toBe(false)
    expect(pluginCanRead(['transactions:write'], '/api/agents/default')).toBe(false)
    expect(pluginCanRead(['transactions:write'], '/api/plugin-store/notes')).toBe(false)
    expect(pluginCanRead(['transactions:write'], '/api/auth/token-info')).toBe(false)
  })

  it('only accepts same-origin /api paths', () => {
    for (const bad of [
      'https://evil.example/api/transactions',
      '//evil.example/api/transactions',
      '/api/../admin',
      '/api/transactions/../accounts',
      '/api/transactions\u0000',
      'api/transactions',
      '/other',
      null,
      42,
    ]) {
      expect(bridgeApiPath(bad)).toBeNull()
      expect(pluginCanRead(['transactions:write', 'accounts:write'], bad as never)).toBe(false)
    }
    expect(bridgeApiPath('/api/categories?x=1#frag')).toBe('/api/categories?x=1#frag')
  })

  it('strips the /api prefix for the shared axios client', () => {
    expect(apiRelativePath('/api/categories')).toBe('/categories')
    expect(apiRelativePath('/api/transactions?page=2')).toBe('/transactions?page=2')
    expect(apiRelativePath('/api')).toBe('/')
  })
})
