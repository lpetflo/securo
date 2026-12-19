import {
  ArrowLeftRight,
  BarChart3,
  Building2,
  Landmark,
  PiggyBank,
  Receipt,
  Repeat,
  SlidersHorizontal,
  Split,
  Tag,
  Target,
  Upload,
  Users,
} from 'lucide-react'
// Relative, not aliased: this file is pulled into the test project,
// which compiles without the `@/*` path mapping (see tsconfig.node.json).
import type { ModuleId } from './modules'

/**
 * Sidebar destinations. Lives outside `app-layout.tsx` so the filtering
 * below can be tested without mounting the whole layout.
 *
 * Every link carries the module it belongs to. That is what makes the
 * "a personal workspace shows exactly what it always showed" guarantee
 * checkable rather than aspirational.
 */
export type NavItem =
  | { type: 'link'; key: string; path: string; icon: React.ElementType; module: ModuleId }
  | { type: 'separator'; labelKey: string }

/** A plugin page shown in the sidebar (ADR 0097): label already localized. */
export interface PluginNavLink {
  type: 'plugin-link'
  key: string
  path: string
  label: string
  icon: string
}

/** What the shell renders: static links and separators, plus plugin pages. */
export type ShellNavItem = NavItem | PluginNavLink

export type PluginNavSection = 'accounts' | 'analysis' | 'setup' | 'plugins'

/** One installed plugin page with a sidebar spot. */
export interface PluginNavEntry {
  pluginId: string
  pageKey: string
  label: string
  icon: string
  section: PluginNavSection
}

const PLUGIN_SECTION_OF: Record<string, PluginNavSection> = {
  'nav.groupAccounts': 'accounts',
  'nav.groupAnalysis': 'analysis',
  'nav.groupSetup': 'setup',
}

/**
 * Place plugin pages after the links of the sidebar section they name, and
 * ones for the `plugins` section under a section of their own at the end.
 * Pure, so the ordering stays checkable without the whole layout.
 */
export function withPluginPages(items: NavItem[], pages: PluginNavEntry[]): ShellNavItem[] {
  const bySection = new Map<PluginNavSection, PluginNavEntry[]>()
  for (const page of pages) {
    const list = bySection.get(page.section) ?? []
    list.push(page)
    bySection.set(page.section, list)
  }
  const linksOf = (section: PluginNavSection | null): PluginNavLink[] =>
    (section ? bySection.get(section) ?? [] : []).map((page) => ({
      type: 'plugin-link',
      key: `plugin:${page.pluginId}:${page.pageKey}`,
      path: `/p/${page.pluginId}/${page.pageKey}`,
      label: page.label,
      icon: page.icon,
    }))

  const out: ShellNavItem[] = []
  let section: PluginNavSection | null = null
  for (const item of items) {
    if (item.type === 'separator') {
      out.push(...linksOf(section))
      out.push(item)
      section = PLUGIN_SECTION_OF[item.labelKey] ?? null
    } else {
      out.push(item)
    }
  }
  out.push(...linksOf(section))

  const pluginPages = linksOf('plugins')
  if (pluginPages.length > 0) {
    // The end of the static list may be a separator that visibleNavItems would
    // never leave dangling; put the plugin section before it so it keeps a link.
    const trailing = out.length > 0 && out[out.length - 1].type === 'separator' ? out.pop()! : null
    out.push({ type: 'separator', labelKey: 'nav.groupPlugins' }, ...pluginPages)
    if (trailing) out.push(trailing)
  }
  return out
}

export const navItems: NavItem[] = [
  // The dashboard ("Painel") is now reachable by clicking the Securo
  // logo + name in the sidebar header — no dedicated menu item to keep
  // the sidebar focused on the main destinations. Transactions sits
  // inside the ACCOUNTS section since it's account-scoped data.
  { type: 'separator', labelKey: 'nav.groupAccounts' },
  { type: 'link', key: 'transactions', path: '/transactions', icon: ArrowLeftRight, module: 'transactions' },
  { type: 'link', key: 'invoices', path: '/invoices', icon: Receipt, module: 'invoices' },
  { type: 'link', key: 'accounts', path: '/accounts', icon: Building2, module: 'accounts' },
  { type: 'link', key: 'import', path: '/import', icon: Upload, module: 'import' },
  { type: 'separator', labelKey: 'nav.groupAnalysis' },
  { type: 'link', key: 'reports', path: '/reports', icon: BarChart3, module: 'reports' },
  { type: 'link', key: 'assets', path: '/assets', icon: Landmark, module: 'assets' },
  { type: 'separator', labelKey: 'nav.groupSetup' },
  { type: 'link', key: 'budgets', path: '/budgets', icon: PiggyBank, module: 'budgets' },
  { type: 'link', key: 'goals', path: '/goals', icon: Target, module: 'goals' },
  { type: 'link', key: 'recurring', path: '/recurring', icon: Repeat, module: 'recurring' },
  { type: 'link', key: 'categories', path: '/categories', icon: Tag, module: 'categories' },
  { type: 'link', key: 'payees', path: '/payees', icon: Users, module: 'payees' },
  { type: 'link', key: 'splitGroups', path: '/groups', icon: Split, module: 'split_groups' },
  { type: 'link', key: 'rules', path: '/rules', icon: SlidersHorizontal, module: 'rules' },
]

/**
 * Drop links whose module is off, then drop any section header left
 * with nothing under it. Without the second pass, hiding a section's
 * only link leaves a floating heading.
 */
export function visibleNavItems(
  items: NavItem[],
  hasModule: (id: ModuleId) => boolean,
): NavItem[] {
  const kept = items.filter((item) => item.type !== 'link' || hasModule(item.module))
  return kept.filter((item, index) => {
    if (item.type !== 'separator') return true
    // Links always follow their own header, so the item right after a
    // header is either one of its links or the next header.
    const next = kept[index + 1]
    return next !== undefined && next.type === 'link'
  })
}
