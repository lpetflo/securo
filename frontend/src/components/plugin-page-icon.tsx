import {
  BarChart3,
  Bookmark,
  Bot,
  Brain,
  Calculator,
  FileText,
  Globe,
  Home,
  Layers,
  Lightbulb,
  LineChart,
  PiggyBank,
  Puzzle,
  Receipt,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Star,
  Table2,
  Tags,
  Target,
  TrendingUp,
  Wallet,
  Wand2,
  type LucideIcon,
} from 'lucide-react'

/** A small curated set of Lucide icons a plugin page may name for its sidebar link. */
const PAGE_ICONS: Record<string, LucideIcon> = {
  sparkles: Sparkles,
  lightbulb: Lightbulb,
  brain: Brain,
  bot: Bot,
  'chart-bar': BarChart3,
  'chart-line': LineChart,
  calculator: Calculator,
  target: Target,
  'piggy-bank': PiggyBank,
  'file-text': FileText,
  puzzle: Puzzle,
  tags: Tags,
  receipt: Receipt,
  shield: ShieldCheck,
  'trending-up': TrendingUp,
  wallet: Wallet,
  settings: Settings,
  search: Search,
  star: Star,
  bookmark: Bookmark,
  'wand-2': Wand2,
  layers: Layers,
  table: Table2,
  globe: Globe,
  home: Home,
}

export function PluginPageIcon({
  name,
  size = 17,
  className,
}: {
  name: string
  size?: number
  className?: string
}) {
  const Icon = PAGE_ICONS[name] ?? Puzzle
  return <Icon size={size} className={className} aria-hidden="true" />
}
