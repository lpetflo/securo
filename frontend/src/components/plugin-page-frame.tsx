import { useTranslation } from 'react-i18next'
import { ShieldAlert } from 'lucide-react'

import { usePluginBridge } from '@/hooks/use-plugin-bridge'
import type { PluginPageBundle } from '@/types'

/**
 * A plugin's page in a sandboxed frame (ADR 0097): scripts only, an opaque
 * origin, no token or storage, and a CSP that lets nothing but the bundle run.
 * The bridge hook gives the page its theme, context and API access.
 */
export function PluginPageFrame({
  pluginId,
  bundle,
  title,
}: {
  pluginId: string
  bundle: PluginPageBundle
  title: string
}) {
  const { t } = useTranslation()
  const { iframeRef, srcdoc, height, unsupported } = usePluginBridge(pluginId, bundle)

  if (unsupported) {
    return (
      <div
        role="alert"
        className="flex flex-col items-center gap-3 rounded-xl border border-dashed px-6 py-14 text-center text-sm text-muted-foreground"
      >
        <ShieldAlert size={22} />
        <p>{t('plugins.pageBridge.unsupported')}</p>
      </div>
    )
  }

  return (
    <div className="w-full" data-testid="plugin-page-frame">
      <iframe
        ref={iframeRef}
        title={title}
        sandbox="allow-scripts"
        srcDoc={srcdoc}
        style={{ height: `${height}px` }}
        className="block w-full rounded-xl border border-border bg-background"
      />
    </div>
  )
}
