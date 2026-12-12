'use client'

import { useI18n } from '@/lib/i18n/i18n-context'
import { useWorkspaceCopy } from './copy'

import { memo, useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type FormEvent, type SetStateAction } from 'react'
import { CalendarClock, ChevronDown, FileText, History, Loader2, PenLine, Play, RefreshCw, Search } from 'lucide-react'
import { Badge, type BadgeProps } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CardContent, CardHeader } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import {
  getWorkspaceUrl, workspaceRequest, type ProjectSchedule, type ProjectTask, type ProjectWorkflow,
  type Workspace, type WorkspaceDeliverable, type WorkspaceFile,
} from '@/lib/workspace'
import { ProjectFiles, ProjectMetadata } from './project-context'
import { ProjectReport } from './project-report'

const MAX_SOURCE_FILES = 6
const TASK_PAGE_SIZE = 24

const statusVariants: Record<ProjectTask['status'], BadgeProps['variant']> = {
  queued: 'subtle',
  running: 'info',
  completed: 'success',
  failed: 'destructive',
  cancelled: 'secondary',
  insufficient_evidence: 'warning',
  awaiting_approval: 'warning',
}

type ProjectHistory = { tasks: ProjectTask[]; schedules: ProjectSchedule[] }

function isPending(task: ProjectTask) {
  return task.status === 'queued' || task.status === 'running'
}

function TaskStatus({ status }: { status: ProjectTask['status'] }) {
  const { t } = useI18n()
  const labels = {
    queued: 'runStatusQueued', running: 'runStatusRunning', completed: 'runStatusCompleted',
    failed: 'runStatusFailed', cancelled: 'runStatusCancelled',
    insufficient_evidence: 'runStatusInsufficientEvidence', awaiting_approval: 'runStatusAwaitingApproval',
  } as const
  return <Badge variant={statusVariants[status]}>{t(labels[status])}</Badge>
}

const TaskHistory = memo(function TaskHistory({ tasks, selectedId, onSelect, refresh, error }: {
  tasks?: ProjectTask[]
  selectedId?: string
  onSelect: (id: string) => void
  refresh: () => Promise<void>
  error: string
}) {
  const copy = useWorkspaceCopy()
  const { language } = useI18n()
  const date = useMemo(() => new Intl.DateTimeFormat(language, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }), [language])
  const [query, setQuery] = useState('')
  const [limit, setLimit] = useState(TASK_PAGE_SIZE)
  const term = query.trim().toLowerCase()
  const matches = useMemo(() => term ? tasks?.filter(task =>
    task.prompt.toLowerCase().includes(term) || task.repository?.toLowerCase().includes(term)
  ) : tasks, [tasks, term])

  return (
    <section aria-label={copy.history} className="min-w-0 space-y-3 py-3">
      <div className="flex items-center gap-2 px-3">
        <h2 className="flex-1 text-sm font-semibold">{copy.history}</h2>
        {matches && <span className="text-xs tabular-nums text-muted-foreground">{matches.length}</span>}
        <Button type="button" variant="ghost" size="icon" onClick={refresh} title={copy.refreshTasks} aria-label={copy.refreshTasks}>
          <RefreshCw aria-hidden="true" className="size-4" />
        </Button>
      </div>
      {tasks && tasks.length > 0 && (
        <div className="relative mx-3">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
          <Input type="search" aria-label={copy.searchTasks} placeholder={copy.searchTasks} value={query}
            className="h-9 bg-background pl-8 text-base xl:text-sm" onChange={event => {
              setQuery(event.target.value)
              setLimit(TASK_PAGE_SIZE)
            }} />
        </div>
      )}
      {error && <p role="alert" className="mx-3 break-words text-sm text-destructive">{error}</p>}
      {!tasks && !error && <p role="status" className="px-3 text-sm text-muted-foreground">{copy.loadingTasks}</p>}
      {matches?.length === 0 && <p role="status" className="px-3 text-sm text-muted-foreground">{term ? copy.noMatches : copy.noTasks}</p>}
      {matches && matches.length > 0 && (
        <ul key={term} className="divide-y divide-border/60 px-2 xl:max-h-[calc(100dvh-21rem)] xl:min-h-48 xl:overflow-y-auto">
          {matches.slice(0, limit).map(task => (
            <li key={task.id} className="py-0.5">
              <button type="button" aria-pressed={task.id === selectedId} onClick={() => onSelect(task.id)}
                className={cn('grid w-full gap-2 rounded-md px-2.5 py-3 text-left text-sm transition-colors hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring',
                  task.id === selectedId && 'bg-primary/10 text-primary hover:bg-primary/10')}>
                <span className="line-clamp-2 break-words font-medium">{task.prompt}</span>
                <span className="flex flex-wrap items-center justify-between gap-1 text-xs tabular-nums text-muted-foreground">
                  {task.created_at && <time dateTime={task.created_at}>{date.format(new Date(task.created_at))}</time>}
                  {task.schedule_id && <CalendarClock aria-label={copy.scheduled} className="size-3.5" />}
                  <TaskStatus status={task.status} />
                </span>
              </button>
            </li>
          ))}
          {matches.length > limit && <li className="py-2">
            <Button type="button" variant="ghost" className="w-full" onClick={() => setLimit(limit + TASK_PAGE_SIZE)}>
              <ChevronDown className="size-4" aria-hidden="true" />{copy.more}
            </Button>
          </li>}
        </ul>
      )}
    </section>
  )
})

export function ProjectWorkspace({ initialWorkspace, files, setFiles }: {
  initialWorkspace: Workspace
  files: WorkspaceFile[]
  setFiles: Dispatch<SetStateAction<WorkspaceFile[]>>
}) {
  const copy = useWorkspaceCopy()
  const { t, language } = useI18n()
  const dateFormat = useMemo(() => new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short' }), [language])
  const workflowLabels = { 'requirements-spec': copy.requirements, 'release-brief': copy.release }
  const repeatLabels = { 1: copy.daily, 7: copy.weekly }
  const url = getWorkspaceUrl(initialWorkspace.id)
  const [history, setHistory] = useState<ProjectHistory | null>(null)
  const [historyError, setHistoryError] = useState('')
  const historyRequest = useRef<AbortController | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [mobileView, setMobileView] = useState<'history' | 'results' | 'edit'>()
  const panels = useRef<HTMLDivElement>(null)
  const selectTask = useCallback((id: string) => {
    setTaskId(id)
    setMobileView('results')
    panels.current?.scrollIntoView({ block: 'start' })
  }, [])
  const [progress, setProgress] = useState<{ taskId: string; message: string } | null>(null)
  const [stops, setStops] = useState<Record<string, { pending: boolean; error?: string }>>({})
  const [workflow, setWorkflow] = useState<ProjectWorkflow>('requirements-spec')
  const [prompt, setPrompt] = useState('')
  const [repository, setRepository] = useState('')
  const [releaseTag, setReleaseTag] = useState('')
  const [repeatDays, setRepeatDays] = useState(0)
  const [firstRun, setFirstRun] = useState('')
  const [updatingSchedule, setUpdatingSchedule] = useState(false)
  const [scheduleError, setScheduleError] = useState('')
  const [fileIds, setFileIds] = useState<string[]>([])
  const [revision, setRevision] = useState<WorkspaceDeliverable | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submissionError, setSubmissionError] = useState('')
  const requestId = useRef<{ id: string; body: string } | null>(null)
  const promptInput = useRef<HTMLTextAreaElement>(null)

  const selected = history?.tasks.find((task) => task.id === taskId) ?? history?.tasks[0]
  const activeTaskId = selected && isPending(selected) ? selected.id : null
  const pending = history?.tasks.some(isPending) ?? false
  const scheduled = history?.schedules.some((schedule) => schedule.enabled) ?? false
  const scheduling = !revision && repeatDays !== 0
  const view = mobileView ?? (selected ? 'results' : historyError ? 'history' : 'edit')

  const refresh = useCallback(() => {
    historyRequest.current?.abort()
    const controller = new AbortController()
    historyRequest.current = controller
    const options = { signal: controller.signal, cache: 'no-store' } as const
    return Promise.all([
      workspaceRequest(`${url}/tasks`, options).then((res): Promise<ProjectTask[]> => res.json()),
      workspaceRequest(`${url}/schedules`, options).then((res): Promise<ProjectSchedule[]> => res.json()),
    ]).then(([tasks, schedules]) => {
      if (controller.signal.aborted) return
      setHistory({ tasks, schedules })
      setHistoryError('')
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) setHistoryError(cause instanceof Error ? cause.message : copy.historyError)
    }).finally(() => {
      if (historyRequest.current === controller) historyRequest.current = null
    })
  }, [url, copy.historyError])

  useEffect(() => {
    void refresh()
    return () => historyRequest.current?.abort()
  }, [refresh])

  useEffect(() => {
    if (!pending && !scheduled) return
    const timer = window.setInterval(() => {
      if (!historyRequest.current) void refresh()
    }, pending ? 2000 : 10000)
    return () => window.clearInterval(timer)
  }, [pending, refresh, scheduled])

  useEffect(() => {
    if (!activeTaskId) return
    const events = new EventSource(`${url}/tasks/${encodeURIComponent(activeTaskId)}/events`)
    events.addEventListener('status', (event: MessageEvent<string>) => {
      const { data } = JSON.parse(event.data)
      if (typeof data?.message === 'string') setProgress({ taskId: activeTaskId, message: data.message })
    })
    events.addEventListener('run_status', (event: MessageEvent<string>) => {
      const { data } = JSON.parse(event.data)
      if (data?.status === 'queued' || data?.status === 'running') return
      events.close()
      void refresh()
    })
    return () => events.close()
  }, [activeTaskId, refresh, url])

  async function runTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting || !prompt.trim()) return
    const startsAt = scheduling ? new Date(firstRun) : null
    if (startsAt && !Number.isFinite(startsAt.getTime())) {
      setSubmissionError(copy.firstRunError)
      return
    }
    const payload = {
      workflow,
      prompt: prompt.trim(),
      file_ids: fileIds.length ? fileIds : undefined,
      repository: workflow === 'release-brief' ? repository.trim() || undefined : undefined,
      release_tag: workflow === 'release-brief' ? releaseTag.trim() || undefined : undefined,
      artifact_id: revision?.id,
      ...(startsAt && { repeat_days: repeatDays, first_run_at: startsAt.toISOString() }),
    }
    const body = JSON.stringify(payload)
    if (requestId.current?.body !== body) {
      const bytes = crypto.getRandomValues(new Uint8Array(16))
      const id = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
      requestId.current = { body, id }
    }
    setSubmitting(true)
    setSubmissionError('')
    try {
      const response = await workspaceRequest(`${url}/${scheduling ? 'schedules' : 'tasks'}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, request_id: requestId.current.id }),
      })
      if (scheduling) {
        setRepeatDays(0)
        setFirstRun('')
      } else {
        const task: ProjectTask = await response.json()
        setHistory((current) => ({
          tasks: [task, ...(current?.tasks.filter(({ id }) => id !== task.id) ?? [])],
          schedules: current?.schedules ?? [],
        }))
        selectTask(task.id)
      }
      requestId.current = null
      setPrompt('')
      setRevision(null)
      void refresh()
    } catch (cause) {
      setSubmissionError(cause instanceof Error ? cause.message : copy.submitError)
    } finally {
      setSubmitting(false)
    }
  }

  async function changeSchedule(schedule: ProjectSchedule, action: 'toggle' | 'delete') {
    setUpdatingSchedule(true)
    setScheduleError('')
    try {
      await workspaceRequest(`${url}/schedules/${encodeURIComponent(schedule.id)}`, action === 'delete'
        ? { method: 'DELETE' }
        : {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: !schedule.enabled }),
        })
      await refresh()
    } catch (cause) {
      setScheduleError(cause instanceof Error ? cause.message : copy.scheduleError)
    } finally {
      setUpdatingSchedule(false)
    }
  }

  function revise(artifact: WorkspaceDeliverable, task: ProjectTask) {
    setRevision(artifact)
    setWorkflow(artifact.workflow)
    setRepository(task.repository ?? '')
    const release = artifact.sources.find((source) => source.kind === 'github_release')
    setReleaseTag(release?.release_tag ?? task.release_tag ?? '')
    setFileIds(task.file_ids ?? [])
    setPrompt('')
    setSubmissionError('')
    setMobileView('edit')
    requestAnimationFrame(() => promptInput.current?.focus())
  }

  async function stopTask(id: string) {
    setStops((current) => ({ ...current, [id]: { pending: true } }))
    try {
      await workspaceRequest(`${url}/tasks/${encodeURIComponent(id)}`, { method: 'DELETE' })
      void refresh()
    } catch (cause) {
      const error = cause instanceof Error ? cause.message : copy.stopError
      setStops((current) => ({ ...current, [id]: { pending: false, error } }))
    }
  }

  return (
    <div className="space-y-4">
      <ProjectMetadata initial={initialWorkspace} url={url} />
      <div ref={panels} className="scroll-mt-16">
        <div role="group" aria-label={t('projectWorkflows')} className="sticky top-14 z-10 flex gap-1 border-y border-border bg-background py-1.5 xl:hidden">
          {([
            ['history', History, copy.history],
            ['results', FileText, copy.results],
            ['edit', PenLine, revision ? copy.revision : copy.newTask],
          ] as const).map(([id, Icon, label]) => (
            <Button key={id} type="button" size="sm" variant="ghost" aria-pressed={view === id} onClick={() => {
              setMobileView(id)
              panels.current?.scrollIntoView({ block: 'start' })
            }} className={cn('h-auto min-h-10 min-w-0 flex-1 gap-1 whitespace-normal px-1', view === id && 'bg-primary/10 text-primary')}>
              <Icon className="size-4 shrink-0" aria-hidden="true" />{label}
            </Button>
          ))}
        </div>
        <div className="grid min-w-0 items-start divide-border bg-card xl:grid-cols-[16rem_minmax(0,1fr)_20rem] xl:divide-x xl:rounded-lg xl:border">
          <div className={cn('min-w-0 xl:sticky xl:top-16 xl:block', view !== 'history' && 'hidden')}>
            <TaskHistory tasks={history?.tasks} selectedId={selected?.id} onSelect={selectTask} refresh={refresh} error={historyError} />
          </div>
        <div className={cn('min-w-0 space-y-1 xl:order-last xl:block xl:self-stretch', view !== 'edit' && 'hidden')}>
          <section>
            <CardHeader className="mb-3 rounded-t-lg border-b border-border/70 bg-surface-subtle/40 px-5 py-3">
              <h2 className="text-sm font-semibold tracking-tight">{revision ? copy.revision : copy.newTask}</h2>
            </CardHeader>
            <CardContent className="px-5 pb-4">
              <form onSubmit={runTask}>
                <fieldset disabled={submitting} className="space-y-3">
                  {revision ? (
                    <div className="flex items-start justify-between gap-2 rounded-md border border-primary/20 bg-primary/5 p-2.5 text-sm">
                      <p className="min-w-0 break-words">{revision.title}</p>
                      <Button type="button" variant="ghost" size="sm" className="-my-1 shrink-0" onClick={() => setRevision(null)}>{copy.cancelRevision}</Button>
                    </div>
                  ) : (
                    <div className="space-y-2">
                      <Label htmlFor="project-workflow">{copy.workflow}</Label>
                      <select id="project-workflow" value={workflow} onChange={(event) => setWorkflow(event.target.value as ProjectWorkflow)}
                        className="h-9 w-full rounded-md border border-input bg-card px-3 text-sm shadow-xs focus-visible:outline-none focus-visible:border-primary/60 focus-visible:ring-2 focus-visible:ring-ring/25">
                        {Object.entries(workflowLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                      </select>
                    </div>
                  )}
                  {workflow === 'release-brief' && (
                    <>
                      <div className="space-y-2">
                        <Label htmlFor="project-repository">{copy.repo}</Label>
                        <Input id="project-repository" value={repository} onChange={(event) => setRepository(event.target.value)} placeholder="owner/repository" required={!revision} />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="project-release-tag">{copy.tag}</Label>
                        <Input id="project-release-tag" value={releaseTag} onChange={(event) => setReleaseTag(event.target.value)} placeholder={copy.latest} />
                      </div>
                    </>
                  )}
                  <div className="space-y-2">
                    <Label htmlFor="project-prompt">{copy.prompt}</Label>
                    <Textarea ref={promptInput} id="project-prompt" value={prompt} maxLength={4000} required
                      onChange={(event) => setPrompt(event.target.value)} placeholder={revision ? copy.revisionHint : copy.promptHint} />
                  </div>
                  {files.length > 0 && (
                    <details className="space-y-2 text-sm">
                      <summary className="w-fit cursor-pointer rounded-sm font-medium tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50">{copy.sourceFiles} · {fileIds.length || copy.recent}</summary>
                      <p className="text-xs text-muted-foreground">{copy.fileLimit.replace('{count}', String(MAX_SOURCE_FILES))}</p>
                      <ul aria-label={copy.sourceFiles} className="max-h-40 space-y-2 overflow-y-auto rounded-md border border-border/70 bg-surface-subtle/40 p-3">
                        {files.map((file) => {
                          const selected = fileIds.includes(file.id)
                          return (
                            <li key={file.id}>
                              <label className="flex items-start gap-2 break-words">
                                <input className="mt-0.5 shrink-0 accent-primary" type="checkbox" checked={selected} disabled={!selected && fileIds.length >= MAX_SOURCE_FILES} onChange={(event) => {
                                  const checked = event.target.checked
                                  setFileIds((current) => checked ? [...current, file.id] : current.filter((id) => id !== file.id))
                                }} />
                                <span className="min-w-0">{file.name}</span>
                              </label>
                            </li>
                          )
                        })}
                      </ul>
                    </details>
                  )}
                  {!revision && (
                    <div className="space-y-2">
                      <Label htmlFor="project-repeat">{copy.repeat}</Label>
                      <select id="project-repeat" value={repeatDays} onChange={(event) => setRepeatDays(Number(event.target.value))}
                        className="h-9 w-full rounded-md border border-input bg-card px-3 text-sm shadow-xs focus-visible:outline-none focus-visible:border-primary/60 focus-visible:ring-2 focus-visible:ring-ring/25">
                        <option value={0}>{copy.once}</option>
                        <option value={1}>{repeatLabels[1]}</option>
                        <option value={7}>{repeatLabels[7]}</option>
                      </select>
                    </div>
                  )}
                  {scheduling && (
                    <div className="space-y-2">
                      <Label htmlFor="project-first-run">{copy.firstRun}</Label>
                      <Input id="project-first-run" type="datetime-local" value={firstRun}
                        onChange={(event) => setFirstRun(event.target.value)} required />
                    </div>
                  )}
                  {submissionError && <p role="alert" className="break-words rounded-lg border border-destructive-border bg-destructive-surface p-3 text-sm text-destructive">{submissionError}</p>}
                  <Button type="submit" className="w-full gap-2" disabled={!prompt.trim() || (scheduling && !firstRun)}>
                    {submitting ? <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden="true" /> : scheduling ? <CalendarClock className="h-4 w-4" aria-hidden="true" /> : <Play className="h-4 w-4" aria-hidden="true" />}
                    {submitting ? copy.submitting : scheduling ? copy.schedule : copy.run}
                  </Button>
                </fieldset>
              </form>
            </CardContent>
          </section>

          {history && history.schedules.length > 0 && (
            <section className="border-t border-border" aria-labelledby="project-schedules-title" aria-busy={updatingSchedule}>
              <CardHeader className="mb-4 rounded-t-lg border-b border-border/70 bg-surface-subtle/40 px-5 py-3.5">
                <h2 id="project-schedules-title" className="text-sm font-semibold tracking-tight">{copy.scheduledTasks}</h2>
              </CardHeader>
              <CardContent className="space-y-3 px-5 pb-5">
                {scheduleError && <p role="alert" className="break-words rounded-lg border border-destructive-border bg-destructive-surface p-3 text-sm text-destructive">{scheduleError}</p>}
                <ul className="max-h-96 space-y-2 overflow-y-auto">
                  {history.schedules.map((schedule) => (
                    <li key={schedule.id} className="space-y-2 rounded-lg border border-border/80 bg-surface-subtle/40 p-3 text-sm">
                      <p className="break-words font-medium">{schedule.prompt}</p>
                      <p className="break-words text-xs text-muted-foreground">
                        {workflowLabels[schedule.workflow]}{schedule.repository && <> · {schedule.repository}{schedule.release_tag && <> · {schedule.release_tag}</>}</>} · {repeatLabels[schedule.repeat_days]}
                      </p>
                      {schedule.enabled ? (
                        <p className="border-t border-border/60 pt-2 text-xs text-muted-foreground">{copy.nextRun} <time className="font-medium tabular-nums text-foreground" dateTime={schedule.next_run_at}>{dateFormat.format(new Date(schedule.next_run_at))}</time></p>
                      ) : <Badge variant="secondary">{copy.paused}</Badge>}
                      <div className="flex flex-wrap gap-1">
                        {schedule.last_task_id && (
                          <Button type="button" variant="outline" size="sm" onClick={() => {
                            if (schedule.last_task_id) selectTask(schedule.last_task_id)
                            void refresh()
                          }}>{copy.latestRun}</Button>
                        )}
                        <Button type="button" variant="ghost" size="sm" disabled={updatingSchedule} onClick={() => void changeSchedule(schedule, 'toggle')}>
                          {schedule.enabled ? copy.pause : copy.resume}
                        </Button>
                        <Button type="button" variant="ghost" size="sm" disabled={updatingSchedule} onClick={() => void changeSchedule(schedule, 'delete')}>
                          {copy.deleteSchedule}
                        </Button>
                      </div>
                    </li>
                  ))}
                </ul>
              </CardContent>
            </section>
          )}

          <ProjectFiles files={files} url={url} onUpload={(file) => setFiles((current) => [file, ...current.filter(({ id }) => id !== file.id)])} />
        </div>
        <section aria-label={copy.results} className={cn('min-w-0 space-y-5 px-4 py-4 sm:px-6 sm:pb-8 xl:col-start-2 xl:row-start-1 xl:block xl:self-stretch', view !== 'results' && 'hidden')}>
            {selected ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div role="status" className="flex flex-wrap items-center gap-2">
                    <span className="text-xs font-medium text-muted-foreground">{workflowLabels[selected.workflow]}</span>
                    {activeTaskId && <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden="true" />}
                    <TaskStatus status={selected.status} />
                    {activeTaskId && progress?.taskId === activeTaskId && <span className="text-sm text-muted-foreground">{progress.message}</span>}
                  </div>
                  {activeTaskId && <Button type="button" variant="outline" size="sm" disabled={stops[selected.id]?.pending} onClick={() => void stopTask(selected.id)}>
                    {stops[selected.id]?.pending ? t('stopping') : copy.stopTask}
                  </Button>}
                </div>
                <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{selected.prompt}</p>
                {activeTaskId && stops[selected.id]?.error && <p role="alert" className="break-words rounded-lg border border-destructive-border bg-destructive-surface p-3 text-sm text-destructive">{stops[selected.id].error}</p>}
                {selected.status === 'failed' && <p role="alert" className="break-words rounded-lg border border-destructive-border bg-destructive-surface p-3 text-sm text-destructive">{selected.error || copy.taskError}</p>}
                {selected.status === 'insufficient_evidence' && <p className="rounded-lg border border-warning-border bg-warning-surface p-3 text-sm text-warning-foreground">{copy.insufficient}</p>}
                {selected.artifact_id && (
                  <ProjectReport key={selected.artifact_id} url={url} artifactId={selected.artifact_id}
                    submitting={submitting} onRevise={report => revise(report, selected)} onSelect={selectTask} />
                )}
              </>
            ) : !history ? (
              <p role="status" className="text-sm text-muted-foreground">{historyError || copy.loadingTasks}</p>
            ) : (
              <div className="flex min-h-48 flex-col items-center justify-center gap-3 text-center">
                <FileText className="size-6 text-muted-foreground" aria-hidden="true" />
                <p className="text-sm font-medium">{copy.empty}</p>
                <Button type="button" size="sm" variant="outline" onClick={() => {
                  setMobileView('edit')
                  requestAnimationFrame(() => promptInput.current?.focus())
                }}><PenLine className="size-4" aria-hidden="true" />{copy.newTask}</Button>
              </div>
            )}
        </section>
        </div>
      </div>
    </div>
  )
}
