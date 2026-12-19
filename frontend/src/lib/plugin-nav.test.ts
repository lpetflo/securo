import { describe, expect, it } from 'vitest'

import { navItems, visibleNavItems, withPluginPages, type PluginNavEntry, type ShellNavItem } from './nav-items'
import { pluginPageNavEntries } from './library'
import type { InstalledPlugin } from '@/types'

function entry(overrides: Partial<PluginNavEntry> = {}): PluginNavEntry {
  return {
    pluginId: 'acme/demo',
    pageKey: 'home',
    label: 'Demo',
    icon: 'sparkles',
    section: 'plugins',
    ...overrides,
  }
}

function keys(items: ShellNavItem[]): string[] {
  return items.map((item) => (item.type === 'separator' ? `sep:${item.labelKey}` : item.type === 'plugin-link' ? `plugin:${item.path}` : item.key))
}

describe('plugin pages in the sidebar', () => {
  it('leaves the static nav untouched when no plugin page asks for a spot', () => {
    const base = visibleNavItems(navItems, () => true)
    expect(withPluginPages(base, [])).toEqual(base)
  })

  it('puts a page after the links of the section it names', () => {
    const base = visibleNavItems(navItems, () => true)
    const result = keys(withPluginPages(base, [entry({ section: 'analysis', label: 'Insights', pageKey: 'insights' })]))
    const analysis = result.indexOf('sep:nav.groupAnalysis')
    const plugin = result.indexOf('plugin:/p/acme/demo/insights')
    const setup = result.indexOf('sep:nav.groupSetup')
    expect(analysis).toBeGreaterThan(-1)
    expect(plugin).toBeGreaterThan(analysis)
    expect(plugin).toBeLessThan(setup)
  })

  it('gives pages for the plugins section their own group at the end', () => {
    const base = visibleNavItems(navItems, () => true)
    const result = keys(withPluginPages(base, [entry({ pageKey: 'one', label: 'One' }), entry({ pageKey: 'two', label: 'Two' })]))
    const sep = result.indexOf('sep:nav.groupPlugins')
    expect(sep).toBe(result.length - 3)
    expect(result.slice(sep)).toEqual(['sep:nav.groupPlugins', 'plugin:/p/acme/demo/one', 'plugin:/p/acme/demo/two'])
  })

  it('lists only installed pages that declare a nav spot', () => {
    const plugin = {
      plugin_id: 'acme/demo',
      pages: [
        { key: 'nav', title: { en: 'Nav page' }, entry: 'ui/a.js', nav: { section: 'analysis', icon: 'lightbulb' } },
        { key: 'hidden', title: { en: 'No nav' }, entry: 'ui/b.js', nav: null },
      ],
    } as unknown as InstalledPlugin
    expect(pluginPageNavEntries([plugin])).toEqual([
      {
        id: 'plugin:acme/demo:page:nav',
        pluginId: 'acme/demo',
        pageKey: 'nav',
        title: { en: 'Nav page' },
        icon: 'lightbulb',
        section: 'analysis',
        path: '/p/acme/demo/nav',
      },
    ])
  })
})
