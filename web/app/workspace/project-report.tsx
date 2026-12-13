'use client'

import { useWorkspaceCopy } from './copy'

import { useEffect, useState } from 'react'
import { Download, History, Loader2, Pencil, RotateCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { getArtifactDownloadUrl } from '@/lib/api'
import { useI18n } from '@/lib/i18n/i18n-context'
import { workspaceRequest, type WorkspaceDeliverable } from '@/lib/workspace'
import { WorkspaceMarkdown } from './workspace-artifacts'

function useReport(url: string, id: string | null) {
  const [report, setReport] = useState<WorkspaceDeliverable>()
  const [error, setError] = useState<string>()
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (!id) return
    const controller = new AbortController()
    const { signal } = controller
    workspaceRequest(`${url}/deliverables/${encodeURIComponent(id)}`, { signal, cache: 'no-store' })
      .then((response): Promise<WorkspaceDeliverable> => response.json())
      .then(result => {
        if (!signal.aborted) setReport(result)
      })
      .catch((cause: unknown) => {
        if (!signal.aborted) setError(cause instanceof Error ? cause.message : String(cause))
      })
    return () => controller.abort()
  }, [url, id, attempt])

  function retry() {
    setError(undefined)
    setAttempt(value => value + 1)
  }

  return { report, error, retry }
}

function OriginalReport({ url, id, reference, onSelect }: {
  url: string
  id: string
  reference: WorkspaceDeliverable['original']
  onSelect: (taskId: string) => void
}) {
  const copy = useWorkspaceCopy()
  const { t } = useI18n()
  // Older revisions only store the artifact ID.
  const { report, error, retry } = useReport(url, reference ? null : id)
  const original = reference ?? report
  return (
    <p className="flex flex-wrap items-center gap-x-2 text-sm text-muted-foreground">
      <span className="inline-flex items-center gap-1"><History className="size-4" aria-hidden="true" />{copy.revisedFrom}</span>
      {original ? (
        <button type="button" className="min-h-9 min-w-0 rounded-sm text-left text-primary underline underline-offset-2 [overflow-wrap:anywhere] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => onSelect(original.task_id)}>{original.title}</button>
      ) : error ? (
        <Button variant="outline" size="sm" onClick={retry}><RotateCw className="size-4" />{t('mcpRetry')}</Button>
      ) : copy.loadingReport}
    </p>
  )
}

export function ProjectReport({ url, artifactId, submitting, onRevise, onSelect }: {
  url: string
  artifactId: string
  submitting: boolean
  onRevise: (report: WorkspaceDeliverable) => void
  onSelect: (taskId: string) => void
}) {
  const copy = useWorkspaceCopy()
  const { t } = useI18n()
  const { report, error, retry } = useReport(url, artifactId)
  if (error) return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-2 text-sm text-destructive">
      <span className="min-w-0 break-words">{error}</span>
      <Button variant="outline" size="sm" onClick={retry}><RotateCw className="size-4" />{t('mcpRetry')}</Button>
    </div>
  )
  if (!report) return (
    <p role="status" className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
      <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />{copy.loadingReport}
    </p>
  )
  return (
    <article className="min-w-0 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h3 className="min-w-0 break-words text-lg font-semibold leading-7">{report.title}</h3>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" disabled={submitting} onClick={() => onRevise(report)}>
            <Pencil className="size-3.5" aria-hidden="true" />{copy.revise}
          </Button>
          <Button variant="outline" size="sm" asChild>
            <a href={`${url}/deliverables/${encodeURIComponent(report.id)}/download`}>
              <Download className="size-4" aria-hidden="true" />{copy.downloadMarkdown}
            </a>
          </Button>
        </div>
      </div>
      {report.based_on && (
        <OriginalReport url={url} id={report.based_on} reference={report.original} onSelect={onSelect} />
      )}
      <WorkspaceMarkdown content={report.content.replace(/^# [^\r\n]+\r?\n/, '')} />
      {report.sources.length > 0 && (
        <section aria-labelledby="project-sources-heading" className="space-y-2 border-t border-border pt-5">
          <h3 id="project-sources-heading" className="font-semibold">{t('studioSources')}</h3>
          <ul className="divide-y divide-border/60 text-sm">
            {report.sources.map(source => {
              const sourceUrl = source.url?.startsWith('https://github.com/')
                ? source.url
                : getArtifactDownloadUrl(source.url ?? undefined)
              return (
                <li key={source.id} className="space-y-1 py-3">
                  <p className="break-words font-medium">
                    <code className="mr-2 rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-xs">{source.id}</code>
                    {sourceUrl ? <a href={sourceUrl} className="text-primary underline underline-offset-2">{source.title}</a> : source.title}
                  </p>
                  {source.snippet && <p className="whitespace-pre-wrap break-words text-muted-foreground">{source.snippet}</p>}
                </li>
              )
            })}
          </ul>
        </section>
      )}
    </article>
  )
}
