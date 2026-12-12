'use client'

import React, { useRef, useState, memo } from 'react'
import Image from 'next/image'
import logo from '@/public/logo.png'
import { cn } from '@/lib/utils'
import { Check, Copy, Pencil, Volume2, VolumeX, Loader2, FolderPlus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { ErrorBoundary } from 'react-error-boundary'
import { toast } from 'sonner'
import type { Message } from '@/types/chat'
import type { StudioSource } from '@/lib/researchStudio'
import { ThinkingProcess } from './message/ThinkingProcess'
import { StorageService } from '@/lib/storage-service'
import { useI18n } from '@/lib/i18n/i18n-context'
import { getApiBaseUrl } from '@/lib/api'

const MessageMarkdown = React.lazy(() => import('./MessageMarkdown'))

// Restrict the plain path to single lines without markup, entities or links.
const plainLine = /^[\p{L}\p{N}][\p{L}\p{N}\p{M} ,，。！？；、：「」『』（）'’!?-]*$/u

// Helper to normalize LaTeX delimiters
const preprocessContent = (content: string) => {
    if (!content) return ''
    return content
        .replace(/\\\(([\s\S]*?)\\\)/g, '$$$1$$') // \( ... \) -> $ ... $
        .replace(/\\\[([\s\S]*?)\\\]/g, '$$$$$1$$$$') // \[ ... \] -> $$ ... $$
}

interface MessageItemProps {
    message: Message
    onEdit?: (id: string, newContent: string) => void
    workspaceId?: string
    sources?: readonly StudioSource[]
    onCitationClick?: (message: Message, sourceIndex: number) => void
}

const MessageItemBase = ({ message, onEdit, workspaceId, sources: studioSources, onCitationClick }: MessageItemProps) => {
  const { t } = useI18n()
  const openCitation = React.useCallback((index: number) => onCitationClick?.(message, index), [message, onCitationClick])
  const isUser = (message.role || '').toLowerCase() === 'user'
  const [copied, setCopied] = useState(false)
  const [saved, setSaved] = useState(false)
  const [isEditing, setIsEditing] = useState(false)
  const [editContent, setEditContent] = useState(message.content)
  const [isPlaying, setIsPlaying] = useState(false)
  const [isTTSLoading, setIsTTSLoading] = useState(false)
  const audioRef = useRef<HTMLAudioElement | null>(null)

  // Preprocess content for Math rendering
  const displayContent = React.useMemo(() => preprocessContent(message.content || ''), [message.content])
  const plainText = <p className="whitespace-pre-wrap">{message.content}</p>

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(message.content)
      setCopied(true)
      toast.success(t('messageCopied'))
      setTimeout(() => setCopied(false), 2000)
    } catch {
      toast.error(t('copyError'))
    }
  }

  const handleSaveToLibrary = () => {
    const success = StorageService.addArtifact({
        type: 'text',
        title: message.content.slice(0, 30) + '...',
        content: message.content,
        tags: ['Saved Chat']
    }, workspaceId)
    if (!success) {
      toast.error(t('libraryWriteFailed'))
      return
    }
    setSaved(true)
    toast.success(t('savedToLibrary'))
    setTimeout(() => setSaved(false), 2000)
  }

  const handleSpeak = async () => {
    // If playing, stop
    if (isPlaying) {
      if (audioRef.current) {
        audioRef.current.pause()
        audioRef.current.currentTime = 0
      } else if ('speechSynthesis' in window) {
        speechSynthesis.cancel()
      }
      setIsPlaying(false)
      return
    }

    // Extract plain text (remove markdown)
    const plainText = message.content
      .replace(/```[\s\S]*?```/g, '') // remove code blocks
      .replace(/`[^`]+`/g, '') // remove inline code
      .replace(/[\[^\]\]+\]\([^)]+\)/g, '$1') // links -> text
      .replace(/[#*_~]/g, '') // remove markdown symbols
      .replace(/\n+/g, ' ') // newlines -> spaces
      .trim()

    if (!plainText) {
      toast.error(t('noReadable'))
      return
    }

    setIsTTSLoading(true)

    try {
      const response = await fetch(`${getApiBaseUrl()}/api/tts/synthesize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: plainText.slice(0, 2000), // limit length
          voice: 'longxiaochun'
        })
      })

      const result = await response.json()

      if (result.success && result.audio) {
        // Create audio and play
        const audio = new Audio(`data:audio/mp3;base64,${result.audio}`)
        audioRef.current = audio

        audio.onended = () => {
          setIsPlaying(false)
        }

        audio.onerror = () => {
          toast.error(t('speechError'))
          setIsPlaying(false)
        }

        await audio.play()
        setIsPlaying(true)
      } else if (response.status === 503) {
        // TTS service unavailable, fallback to browser
        fallbackToWebTTS(plainText)
      } else {
        toast.error(result.error || t('speechError'))
      }
    } catch (error) {
      console.error('TTS error:', error)
      // Fallback
      fallbackToWebTTS(plainText)
    } finally {
      setIsTTSLoading(false)
    }
  }

  const fallbackToWebTTS = (text: string) => {
    if ('speechSynthesis' in window) {
      const utterance = new SpeechSynthesisUtterance(text.slice(0, 500))
      audioRef.current = null
      utterance.lang = document.documentElement.lang
      utterance.onend = () => setIsPlaying(false)
      utterance.onerror = event => {
        if (event.error !== 'canceled' && event.error !== 'interrupted') toast.error(t('speechError'))
        setIsPlaying(false)
      }
      speechSynthesis.speak(utterance)
      setIsPlaying(true)
    } else {
      toast.error(t('speechUnsupported'))
    }
  }
  
  const handleSaveEdit = () => {
    if (onEdit && editContent.trim() !== message.content) {
        onEdit(message.id, editContent)
    }
    setIsEditing(false)
  }

  const tools = message.toolInvocations || []
  const processEvents = message.processEvents || []
  const isThinking = Boolean(message.isStreaming)
  const sources = (message.sources ?? []).filter(({ url }) => /^https?:\/\//i.test(url))
  const showThinking = !isUser && !isEditing && (isThinking || tools.length > 0 || processEvents.length > 0)
  const hideAssistantBubble =
    !isUser && !isEditing && !displayContent.trim() && sources.length === 0 && (isThinking || !!message.runStatus)


  return (
    <div
      className={cn(
        'group flex w-full gap-3 py-5 sm:py-6',
        isUser ? 'justify-end' : 'justify-start'
      )}
    >
            <div className={cn(
                'flex min-w-0 flex-col',
                isUser ? "max-w-[90%] md:max-w-[85%] items-end ml-auto" : "w-full max-w-full items-start mr-auto",
      )}>
        {!isUser && (
          <div className="mb-3 flex items-center gap-2.5 text-sm font-semibold tracking-tight text-foreground">
            <Image src={logo} alt="" width={24} height={24} className="shrink-0 object-contain" />
            Weaver
          </div>
        )}
        
        {/* Thinking Process */}
        {showThinking && (
          <ThinkingProcess
            tools={tools}
            artifacts={message.artifacts}
            events={processEvents}
            metrics={message.metrics}
            startedAt={message.createdAt}
            completedAt={message.completedAt}
            isThinking={isThinking}
          />
        )}

        {/* Message Bubble OR Edit Mode */}
        {isEditing ? (
            <div className="w-full rounded-lg border border-primary/40 bg-card p-4 shadow-surface">
                <textarea 
                    aria-label={t('editMessage')}
                    value={editContent} 
                    onChange={e => setEditContent(e.target.value)} 
                    className="w-full bg-transparent resize-none focus:outline-none min-h-[100px] text-sm leading-relaxed"
                />
                <div className="flex justify-end gap-2 mt-3">
                    <Button size="sm" variant="ghost" onClick={() => setIsEditing(false)}>{t('cancel')}</Button>
                    <Button size="sm" disabled={!editContent.trim()} onClick={handleSaveEdit}>{t('saveAndSubmit')}</Button>
                </div>
            </div>
        ) : hideAssistantBubble ? null : (
          <>
            <div className={cn(
                "relative min-w-0",
                isUser
                  ? "rounded-xl rounded-tr-sm bg-primary px-4 py-3 text-primary-foreground shadow-surface dark:border dark:border-primary/30 dark:bg-primary/20 dark:text-foreground"
                  : "w-full text-foreground"
              )}
            >
              <div className={cn(
                  "prose max-w-none break-words text-[15px] leading-7",
                  isUser && "prose-on-primary"
              )}>
                {plainLine.test(displayContent) ? plainText : displayContent && (
                  <ErrorBoundary fallback={plainText}>
                    <React.Suspense fallback={plainText}>
                      <MessageMarkdown content={displayContent} workspaceId={workspaceId} sources={message.sources?.length ? message.sources : studioSources} onCitationClick={onCitationClick ? openCitation : undefined} />
                    </React.Suspense>
                  </ErrorBoundary>
                )}

                {sources.length > 0 && (
                  <details open={message.runStatus === 'insufficient_evidence'} className="not-prose mt-5 overflow-hidden rounded-lg border border-border/80 bg-card text-sm text-muted-foreground shadow-xs">
                    <summary className="cursor-pointer px-3.5 py-2.5 font-medium text-foreground transition-colors hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset">{t('studioSourceCount').replace('{count}', String(sources.length))}</summary>
                    <ol className="ml-8 list-decimal space-y-2 border-t border-border/70 py-3 pr-4 marker:text-muted-foreground">
                      {sources.map((source, index) => (
                        <li key={`${source.url}-${index}`}>
                          <a href={source.url} target="_blank" rel="noreferrer" className="break-words text-primary underline decoration-primary/30 underline-offset-4 hover:decoration-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50">{source.title || source.url}</a>
                        </li>
                      ))}
                    </ol>
                  </details>
                )}

                {message.attachments && message.attachments.length > 0 && (
                  <div className="not-prose mt-3 grid grid-cols-2 gap-2">
                    {message.attachments.map((att, idx) => (
                      <div key={idx} className="rounded-md overflow-hidden border bg-background/60">
                        {att.preview ? (
                          <img
                            src={att.preview}
                            alt={att.name || `attachment-${idx}`}
                            className="w-full h-auto max-h-40 object-cover bg-white"
                          />
                        ) : (
                          <div className="p-3 text-xs text-muted-foreground">
                            {att.name || 'Image attachment'}
                          </div>
                        )}
                        <div className="truncate border-t border-border/70 px-2 py-1.5 text-xs text-muted-foreground">
                          {att.name || att.mime || 'Image'}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
                
                {/* Intentionally no typing indicator here; the Thinking row covers streaming state. */}
              </div>
            </div>

              {/* Actions: Copy, Speak & Edit */}
              <div className={cn("mt-2 flex items-center gap-1 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100", (copied || saved || isPlaying || isTTSLoading) && "opacity-100")}>
                 {/* Copy Button - Available for both roles */}
                 {message.content && (
                    <Button
                        variant="ghost"
                        size="icon"
                        type="button"
                        aria-label={t(copied ? 'messageCopied' : 'copyMessage')}
                        title={t(copied ? 'messageCopied' : 'copyMessage')}
                        className="h-7 w-7 text-muted-foreground hover:text-foreground"
                        onClick={handleCopy}
                    >
                        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    </Button>
                 )}

                 {!isUser && message.content && (
                    <>
                      <Button
                          variant="ghost"
                          size="icon"
                          type="button"
                          aria-label={t(isPlaying ? 'stopSpeaking' : 'speakMessage')}
                          title={t(isPlaying ? 'stopSpeaking' : 'speakMessage')}
                          className={cn(
                            "h-7 w-7 text-muted-foreground hover:text-foreground",
                            isPlaying && "text-primary"
                          )}
                          onClick={handleSpeak}
                          disabled={isTTSLoading}
                      >
                          {isTTSLoading ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : isPlaying ? (
                            <VolumeX className="h-3.5 w-3.5" />
                          ) : (
                            <Volume2 className="h-3.5 w-3.5" />
                          )}
                      </Button>
                      <Button
                          variant="ghost"
                          size="icon"
                          type="button"
                          aria-label={t(saved ? 'savedToLibrary' : 'saveToLibrary')}
                          title={t(saved ? 'savedToLibrary' : 'saveToLibrary')}
                          className="h-7 w-7 text-muted-foreground hover:text-foreground"
                          onClick={handleSaveToLibrary}
                      >
                          {saved ? <Check className="h-3.5 w-3.5 text-success" /> : <FolderPlus className="h-3.5 w-3.5" />}
                      </Button>
                    </>
                 )}
                 {isUser && onEdit && (
                    <Button 
                        variant="ghost" 
                        size="icon" 
                        type="button"
                        aria-label={t('editMessage')}
                        title={t('editMessage')}
                        className="h-7 w-7 text-muted-foreground hover:text-foreground"
                        onClick={() => setIsEditing(true)}
                    >
                        <Pencil className="h-3.5 w-3.5" />
                    </Button>
                 )}
              </div>
          </>
        )}
      </div>
    </div>
  )
}

export const MessageItem = memo(MessageItemBase)
