'use client'

import { useEffect, useState, type FormEvent } from 'react'
import Link from 'next/link'
import dynamic from 'next/dynamic'
import Image from 'next/image'
import logo from '@/public/logo.png'
import { ArrowLeft, FileSpreadsheet, FolderOpen, Plus, Sun, Moon, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { cn } from '@/lib/utils'
import { getWorkspaceUrl, workspaceRequest, type Workspace } from '@/lib/workspace'
import { ProjectWorkspace } from './project-workspace'
import { useTheme } from '@/components/theme-provider'
import { useI18n } from '@/lib/i18n/i18n-context'

function LoadingPanel() {
  const { t } = useI18n()
  return <p role="status" className="flex items-center gap-2 py-5 text-sm text-muted-foreground">
    <Loader2 className="size-4 animate-spin" aria-hidden="true" />{t('loadingWorkspace')}
  </p>
}

const WorkspacePanel = dynamic(() => import('./workspace-panel').then(module => module.WorkspacePanel), {
  loading: LoadingPanel,
})

const STORAGE_KEY = 'weaver-workspace-id'
type WorkspaceView = 'project' | 'csv'

function WorkspaceContent({ workspace, view }: { workspace: Workspace; view: WorkspaceView }) {
  const [files, setFiles] = useState(workspace.files)
  // Keep drafts and pending analysis alive after the first visit.
  const [csvOpened, setCsvOpened] = useState(view === 'csv')
  if (!csvOpened && view === 'csv') setCsvOpened(true)

  return (
    <>
      <div hidden={view !== 'project'}>
        <ProjectWorkspace initialWorkspace={workspace} files={files} setFiles={setFiles} />
      </div>
      {csvOpened && <div hidden={view !== 'csv'}>
        <WorkspacePanel initialWorkspace={workspace} files={files} setFiles={setFiles} />
      </div>}
    </>
  )
}

export default function WorkspacePage() {
  const { setTheme } = useTheme()
  const { t } = useI18n()
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [view, setView] = useState<WorkspaceView>('project')
  const [openedCount, setOpenedCount] = useState(0)
  const [openId, setOpenId] = useState('')
  const [loading, setLoading] = useState(true)
  const [request, setRequest] = useState<'open' | 'create' | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    const requestedId = new URLSearchParams(window.location.search).get('workspace_id')
    const savedId = requestedId || localStorage.getItem(STORAGE_KEY)
    const restore = savedId
      ? workspaceRequest(getWorkspaceUrl(savedId), { signal: controller.signal, cache: 'no-store' }).then((res) => res.json())
      : Promise.resolve(null)
    restore.then((saved) => {
      if (controller.signal.aborted) return
      if (requestedId && saved) localStorage.setItem(STORAGE_KEY, saved.id)
      setWorkspace(saved)
    }).catch((cause: Error) => {
      if (controller.signal.aborted) return
      setOpenId(savedId ?? '')
      setError(cause.message)
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [])

  async function loadWorkspace(id?: string) {
    setRequest(id ? 'open' : 'create')
    setError(null)
    try {
      const response = await workspaceRequest(getWorkspaceUrl(id), id ? { cache: 'no-store' } : { method: 'POST' })
      const next: Workspace = await response.json()
      localStorage.setItem(STORAGE_KEY, next.id)
      const currentUrl = new URL(window.location.href)
      if (currentUrl.searchParams.has('workspace_id')) {
        currentUrl.searchParams.set('workspace_id', next.id)
        window.history.replaceState(null, '', currentUrl)
      }
      setWorkspace(next)
      setOpenedCount((count) => count + 1)
      setOpenId('')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('couldNotOpenWorkspace'))
    } finally {
      setRequest(null)
    }
  }

  function openWorkspace(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const id = openId.trim()
    if (id) void loadWorkspace(id)
  }

  const busy = loading || request !== null

  return (
    <main className="min-h-dvh bg-surface-subtle/50">
      <header className="sticky top-0 z-30 h-14 border-b border-border/80 bg-background/90 backdrop-blur-md">
        <div className="flex h-full w-full items-center justify-between gap-2 px-4 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-2 sm:gap-4">
            <div className="flex shrink-0 items-center gap-2">
              <Image src={logo} alt="" width={28} height={28} className="shrink-0 object-contain" />
              <span className="sr-only text-base font-semibold tracking-tight sm:not-sr-only">Weaver</span>
            </div>
            <Button variant="ghost" size="sm" asChild>
              <Link href="/" className="gap-1.5"><ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />{t('backToChat')}</Link>
            </Button>
          </div>
          <div className="flex shrink-0 items-center gap-1 sm:gap-2">
            <Button type="button" variant="ghost" size="icon" onClick={() => setTheme(document.documentElement.classList.contains('dark') ? 'light' : 'dark')} aria-label={t('toggleTheme')} title={t('toggleTheme')} className="text-muted-foreground hover:text-foreground">
              <Sun className="h-4 w-4 dark:hidden" />
              <Moon className="hidden h-4 w-4 dark:block" />
            </Button>
            {workspace && <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void loadWorkspace()} className="gap-2">
              <Plus className="h-4 w-4" aria-hidden="true" />{request === 'create' ? t('creating') : t('newWorkspace')}
            </Button>}
          </div>
        </div>
      </header>

      <div className={cn('mx-auto w-full px-4 py-5 sm:px-6 sm:py-6 lg:px-8', workspace ? 'max-w-[1440px]' : 'max-w-3xl sm:pt-16')}>
        <div className={cn('mb-4 flex flex-col justify-between gap-4', workspace && 'lg:flex-row lg:items-center')}>
          {view === 'project' ? (
            <div className="flex items-center gap-2.5">
              <FolderOpen className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
              <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{t('projectWorkspace')}</h1>
            </div>
          ) : (
            <div>
              <div className="flex items-center gap-2.5">
                <FileSpreadsheet className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
                <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{t('csvAgentWorkbench')}</h1>
              </div>
              <p className="mt-1 text-sm text-muted-foreground">{t('csvWorkbenchSubtitle')}</p>
            </div>
          )}
          {!workspace && !loading && (
            <div className="flex flex-wrap items-center justify-between gap-4 border-b border-border py-4">
              <h2 className="text-base font-medium">{t('startWorkspace')}</h2>
              <Button type="button" disabled={busy} className="h-10 w-full gap-2 sm:w-auto" onClick={() => void loadWorkspace()}>
                <Plus className="size-4" aria-hidden="true" />{request === 'create' ? t('creating') : t('createWorkspace')}
              </Button>
            </div>
          )}
          <div className="w-full min-w-0 lg:w-auto">
            <form onSubmit={openWorkspace} className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3">
              <Label htmlFor="workspace-id" className="shrink-0 text-sm">{t('openByWorkspaceId')}</Label>
              <div className="flex min-w-0 flex-1 gap-2">
                <Input id="workspace-id" value={openId} onChange={(event) => setOpenId(event.target.value)} disabled={busy} className={cn('h-9 min-w-0 bg-card font-mono text-base sm:text-sm', workspace && 'sm:w-48')} />
                <Button type="submit" size="sm" variant="outline" className="h-9" disabled={busy || !openId.trim()}>{request === 'open' ? t('opening') : t('open')}</Button>
              </div>
            </form>
          </div>
        </div>

        {error && <p role="alert" className="mb-4 break-words rounded-lg border border-destructive-border bg-destructive-surface p-3 text-sm text-destructive">{error}</p>}
        {workspace ? (
          <>
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div role="group" aria-label={t('workspace')} className="inline-flex flex-wrap gap-1 rounded-lg border border-border/70 bg-surface-subtle p-1">
                <Button type="button" variant="ghost" size="sm" className={cn('h-8 border border-transparent', view === 'project' ? 'border-primary/25 bg-card font-semibold text-primary shadow-xs hover:bg-card hover:text-primary' : 'text-muted-foreground')} aria-pressed={view === 'project'} onClick={() => setView('project')}>{t('projectWorkflows')}</Button>
                <Button type="button" variant="ghost" size="sm" className={cn('h-8 border border-transparent', view === 'csv' ? 'border-primary/25 bg-card font-semibold text-primary shadow-xs hover:bg-card hover:text-primary' : 'text-muted-foreground')} aria-pressed={view === 'csv'} onClick={() => setView('csv')}>{t('csvAnalysis')}</Button>
              </div>
              <p className="flex min-w-0 flex-wrap items-center gap-2 text-xs text-muted-foreground">
                {t('workspaceIdLabel')} <code className="break-all rounded-md border border-border/70 bg-card px-2 py-1 font-mono tabular-nums text-foreground">{workspace.id}</code>
              </p>
            </div>
            <WorkspaceContent key={`${workspace.id}-${openedCount}`} workspace={workspace} view={view} />
          </>
        ) : loading ? <LoadingPanel /> : null}
      </div>
    </main>
  )
}
