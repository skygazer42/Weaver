'use client'

import { useEffect, useRef, useState } from 'react'
import { Loader2, Mic, MicOff } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { getApiBaseUrl } from '@/lib/api'
import type { createChatDraft } from '@/lib/chatDraft'
import { useI18n } from '@/lib/i18n/i18n-context'
import { cn } from '@/lib/utils'

type Recognition = {
  lang: string
  start(): void
  stop(): void
  abort(): void
  onend: () => void
  onerror: () => void
  onresult: (event: { results: SpeechRecognitionResultList }) => void
}

function encodeRecording(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1])
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}

export function VoiceInput({ draft }: { draft: ReturnType<typeof createChatDraft> }) {
  const { t } = useI18n()
  const [phase, setPhase] = useState<'idle' | 'requesting' | 'listening' | 'processing'>('idle')
  const capture = useRef<AbortController | null>(null)
  const stop = useRef<(() => void) | null>(null)

  useEffect(() => {
    const cancel = () => {
      capture.current?.abort()
      capture.current = null
      stop.current = null
    }
    const onPageHide = () => {
      cancel()
      setPhase('idle')
    }
    window.addEventListener('pagehide', onPageHide)
    return () => {
      window.removeEventListener('pagehide', onPageHide)
      cancel()
    }
  }, [])

  function startBrowserRecognition(signal: AbortSignal) {
    const Speech = (window as Window & { webkitSpeechRecognition?: new () => Recognition }).webkitSpeechRecognition
    if (!Speech) {
      toast.error(t('speechUnsupported'))
      setPhase('idle')
      return
    }
    const recognition = new Speech()
    recognition.lang = document.documentElement.lang
    recognition.onresult = event => {
      if (signal.aborted) return
      const text = Array.from(event.results).filter(result => result.isFinal).map(result => result[0].transcript).join('')
      if (text) draft.set(previous => [previous, text].filter(Boolean).join(' '))
    }
    recognition.onend = () => {
      signal.removeEventListener('abort', cancel)
      if (!signal.aborted) setPhase('idle')
    }
    recognition.onerror = () => {
      if (!signal.aborted) toast.error(t('recognitionFailed'))
    }
    const cancel = () => recognition.abort()
    signal.addEventListener('abort', cancel, { once: true })
    stop.current = () => recognition.stop()
    recognition.start()
    setPhase('listening')
    toast.info(t('speechFallback'))
  }

  async function transcribe(blob: Blob, format: string, signal: AbortSignal) {
    if (signal.aborted) return
    setPhase('processing')
    try {
      const audio = await encodeRecording(blob)
      if (signal.aborted) return
      const response = await fetch(`${getApiBaseUrl()}/api/asr/recognize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal,
        body: JSON.stringify({ audio_data: audio, format, sample_rate: 16000, language_hints: ['zh', 'en'] }),
      })
      if (signal.aborted) return
      if (response.status === 503) {
        startBrowserRecognition(signal)
        return
      }
      const result = await response.json()
      if (signal.aborted) return
      if (result.success && result.text) {
        draft.set(previous => [previous, result.text].filter(Boolean).join(' '))
        toast.success(t('speechRecognized'))
      } else toast.error(result.error || t('recognitionFailed'))
    } catch {
      if (!signal.aborted) toast.error(t('recognitionFailed'))
    }
    if (!signal.aborted) setPhase('idle')
  }

  async function start() {
    capture.current?.abort()
    const controller = new AbortController()
    capture.current = controller
    const { signal } = controller
    setPhase('requesting')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { sampleRate: 16000, channelCount: 1, echoCancellation: true, noiseSuppression: true },
      })
      const release = () => stream.getTracks().forEach(track => track.stop())
      if (signal.aborted) {
        release()
        return
      }
      signal.addEventListener('abort', release, { once: true })
      const format = MediaRecorder.isTypeSupported('audio/webm') ? 'webm' : 'mp4'
      const recorder = new MediaRecorder(stream, { mimeType: 'audio/' + format })
      const chunks: Blob[] = []
      recorder.ondataavailable = event => {
        if (!signal.aborted && event.data.size) chunks.push(event.data)
      }
      recorder.onstop = () => {
        if (signal.aborted) return
        signal.removeEventListener('abort', release)
        release()
        if (chunks.length) void transcribe(new Blob(chunks, { type: recorder.mimeType }), format, signal)
        else setPhase('idle')
      }
      stop.current = () => {
        if (recorder.state !== 'inactive') recorder.stop()
      }
      recorder.start(100)
      setPhase('listening')
      toast.info(t('recording'))
    } catch {
      if (signal.aborted) return
      controller.abort()
      toast.error(t('micDenied'))
      setPhase('idle')
    }
  }

  const listening = phase === 'listening'
  const busy = phase === 'processing' || phase === 'requesting'
  const label = t(listening ? 'stopRecording' : 'recordVoice')
  return (
    <Button type="button" size="icon" variant="ghost" disabled={busy}
      aria-label={label} title={label} aria-pressed={listening}
      onClick={listening ? () => stop.current?.() : start}
      className={cn('rounded-full text-muted-foreground hover:text-foreground', listening && 'bg-destructive-surface text-destructive hover:bg-destructive/15')}>
      {busy ? <Loader2 className="size-4 motion-safe:animate-spin" /> : listening ? <MicOff className="size-4" /> : <Mic className="size-4" />}
    </Button>
  )
}
