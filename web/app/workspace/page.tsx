'use client'

import { useEffect, useState, type FormEvent } from 'react'
import Link from 'next/link'
import dynamic from 'next/dynamic'
import Image from 'next/image'
import logo from '@/public/logo.png'
import { ArrowLeft, Check, ChevronsUpDown, Copy, FileSpreadsheet, FolderOpen, Plus, Sun, Moon, Loader2 } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { cn } from '@/lib/utils'
import { getWorkspaceUrl, workspaceRequest, type Workspace } from '@/lib/workspace'
import { ProjectWorkspace } from './project-workspace'
import { useTheme } from '@/components/theme-provider'
import { useI18n } from '@/lib/i18n/i18n-context'
import { useWorkspaceCopy } from './copy'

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
  const copy = useWorkspaceCopy()
  const [switching, setSwitching] = useState(false)
  const [copied, setCopied] = useState(false)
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
      setSwitching(false)
      setCopied(false)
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
  const openForm = (
    <form onSubmit={openWorkspace} className="min-w-0 space-y-2">
      <Label htmlFor="workspace-id">{t('openByWorkspaceId')}</Label>
      <div className="flex min-w-0 gap-2">
        <Input id="workspace-id" value={openId} onChange={(event) => setOpenId(event.target.value)} disabled={busy}
          className="h-10 min-w-0 bg-card font-mono text-base sm:text-sm" />
        <Button type="submit" variant="outline" className="h-10" disabled={busy || !openId.trim()}>
          {request === 'open' ? t('opening') : t('open')}
        </Button>
      </div>
    </form>
  )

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
              <Link href="/" aria-label={t('backToChat')} title={t('backToChat')} className="gap-1.5">
                <ArrowLeft className="size-4" aria-hidden="true" />
                <span className="hidden min-[380px]:inline">{t('backToChat')}</span>
              </Link>
            </Button>
          </div>
          <div className="flex shrink-0 items-center gap-1 sm:gap-2">
            <Button type="button" variant="ghost" size="icon" onClick={() => setTheme(document.documentElement.classList.contains('dark') ? 'light' : 'dark')} aria-label={t('toggleTheme')} title={t('toggleTheme')} className="text-muted-foreground hover:text-foreground">
              <Sun className="h-4 w-4 dark:hidden" />
              <Moon className="hidden h-4 w-4 dark:block" />
            </Button>
            {workspace && <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void loadWorkspace()}
              aria-label={request === 'create' ? t('creating') : t('newWorkspace')} title={t('newWorkspace')} className="gap-2">
              <Plus className="size-4" aria-hidden="true" />
              <span className="hidden sm:inline">{request === 'create' ? t('creating') : t('newWorkspace')}</span>
            </Button>}
          </div>
        </div>
      </header>

      <div className={cn('mx-auto w-full px-4 py-4 sm:px-6 lg:px-8', workspace ? 'max-w-[1536px]' : 'max-w-2xl sm:pt-16')}>
        {!workspace && !loading && (
          <div className="space-y-5">
            <div className="flex items-center gap-2.5">
              <FolderOpen className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
              <h1 className="text-xl font-semibold sm:text-2xl">{t('projectWorkspace')}</h1>
            </div>
            <div className="border-b border-border pb-5">
              <Button type="button" disabled={busy} className="h-10 w-full gap-2 sm:w-auto" onClick={() => void loadWorkspace()}>
                <Plus className="size-4" aria-hidden="true" />{request === 'create' ? t('creating') : t('createWorkspace')}
              </Button>
            </div>
            {openForm}
          </div>
        )}

        {error && !switching && <p role="alert" className="my-4 break-words rounded-lg border border-destructive-border bg-destructive-surface p-3 text-sm text-destructive">{error}</p>}
        {workspace ? (
          <>
            <h1 className="sr-only">{view === 'project' ? t('projectWorkspace') : t('csvAgentWorkbench')}</h1>
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
              <div role="group" aria-label={t('workspace')} className="inline-flex flex-wrap gap-1">
                {([['project', FolderOpen, t('projectWorkflows')], ['csv', FileSpreadsheet, t('csvAnalysis')]] as const).map(([id, Icon, label]) => (
                  <Button key={id} type="button" variant="ghost" size="sm"
                    className={cn('gap-1.5 px-1.5 min-[380px]:px-2.5', view === id ? 'bg-primary/10 font-semibold text-primary hover:bg-primary/10 hover:text-primary' : 'text-muted-foreground')}
                    aria-pressed={view === id} onClick={() => setView(id)}>
                    <Icon className="hidden size-4 min-[380px]:block" aria-hidden="true" />{label}
                  </Button>
                ))}
              </div>
              <Popover open={switching} onOpenChange={open => {
                setSwitching(open)
                setCopied(false)
                if (!open) setError(null)
              }}>
                <PopoverTrigger asChild>
                  <Button variant="ghost" size="sm" aria-label={copy.switchWorkspace} title={copy.switchWorkspace} className="gap-1.5 px-2 text-muted-foreground">
                    <ChevronsUpDown className="size-4" aria-hidden="true" /><span className="hidden sm:inline">{copy.switchWorkspace}</span>
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="end" aria-label={copy.switchWorkspace} className="w-96 max-w-[calc(100vw-2rem)] space-y-4">
                  {openForm}
                  {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
                  <div className="border-t border-border pt-3 text-xs text-muted-foreground">
                    {t('workspaceIdLabel')}
                    <div className="flex items-center justify-between gap-2">
                      <code className="break-all font-mono text-foreground">{workspace.id}</code>
                      <Button type="button" size="icon" variant="ghost" className="shrink-0"
                        aria-label={copied ? t('artifactCopied') : copy.copyId} title={copy.copyId}
                        onClick={async () => {
                          try {
                            await navigator.clipboard.writeText(workspace.id)
                            setCopied(true)
                          } catch {
                            toast.error(copy.copyFailed)
                          }
                        }}>
                        {copied ? <Check className="size-4 text-success" /> : <Copy className="size-4" />}
                      </Button>
                    </div>
                  </div>
                </PopoverContent>
              </Popover>
            </div>
            <WorkspaceContent key={`${workspace.id}-${openedCount}`} workspace={workspace} view={view} />
          </>
        ) : loading ? <LoadingPanel /> : null}
      </div>
    </main>
  )
}
