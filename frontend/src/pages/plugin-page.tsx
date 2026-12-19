import { Link, useParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Puzzle, RefreshCw } from 'lucide-react'

import { PluginPageFrame } from '@/components/plugin-page-frame'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { plugins as pluginsApi } from '@/lib/api'
import { localized } from '@/lib/localized-text'

/** A page an installed plugin brings, mounted from its own bundle (ADR 0097). */
export default function PluginPage() {
  const { owner = '', name = '', page: pageKey = '' } = useParams()
  const pluginId = `${owner}/${name}`
  const { t, i18n } = useTranslation()

  const { data, isError, error, isFetching, refetch } = useQuery({
    queryKey: ['plugins', 'page-bundle', pluginId, pageKey],
    queryFn: () => pluginsApi.pageBundle(pluginId, pageKey),
    retry: false,
  })

  if (data) {
    return (
      <PluginPageFrame pluginId={pluginId} bundle={data} title={localized(data.title, i18n.language)} />
    )
  }

  if (isError && !isFetching) {
    const status = (error as { response?: { status?: number } } | null)?.response?.status
    const messageKey =
      status === 404
        ? 'plugins.pageBridge.notFound'
        : status === 503
          ? 'plugins.pageBridge.unavailable'
          : 'plugins.pageBridge.loadFailed'
    return (
      <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed px-6 py-14 text-center text-sm text-muted-foreground">
        <Puzzle size={22} />
        <p>{t(messageKey)}</p>
        <div className="flex flex-wrap items-center justify-center gap-2">
          <Button asChild variant="outline" size="sm">
            <Link to={`/plugins/${owner}/${name}`}>{t('plugins.pageBridge.backToPlugin')}</Link>
          </Button>
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            <RefreshCw size={14} className="me-1" />
            {t('common.retry')}
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-3" aria-busy="true">
      <Skeleton className="h-8 w-56" />
      <Skeleton className="h-[480px] w-full rounded-xl" />
    </div>
  )
}
