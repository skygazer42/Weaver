'use client'

import React, { lazy, Suspense, useState } from 'react'
import { Check, Copy, ChevronDown, ChevronRight } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { toast } from 'sonner'
import { ErrorBoundary } from 'react-error-boundary'
import { useI18n } from '@/lib/i18n/i18n-context'

const HighlightedCode = lazy(() => import('./HighlightedCode'))

interface CodeBlockProps {
  language: string
  value: string
  defaultCollapsed?: boolean
  showHeader?: boolean
}

export function CodeBlock({ language, value, defaultCollapsed = false, showHeader = true }: CodeBlockProps) {
  const { t } = useI18n()
  const lines = value.split('\n').length
  const [copied, setCopied] = useState(false)
  const [isCollapsed, setIsCollapsed] = useState(defaultCollapsed)
  const plain = <pre className="whitespace-pre-wrap break-words p-4 font-mono text-[13px] leading-[1.7]">{value}</pre>

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      toast.success(t('codeCopied'))
      setTimeout(() => setCopied(false), 2000)
    } catch {
      toast.error(t('copyError'))
    }
  }

  return (
    <div className="not-prose relative my-4 w-full overflow-hidden rounded-lg border border-[#30363d] bg-[#0d1117] text-[#e6edf3] shadow-surface">
      {showHeader && <div className="flex items-center justify-between gap-3 border-b border-[#30363d] bg-[#161b22] px-3 py-1.5">
        <button
          type="button"
          onClick={() => setIsCollapsed(!isCollapsed)}
          aria-label={t(isCollapsed ? 'expandCode' : 'collapseCode')}
          aria-expanded={!isCollapsed}
          className="flex min-w-0 items-center gap-2 rounded px-1 py-1 text-xs text-[#9da7b3] transition-colors hover:text-[#e6edf3] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {isCollapsed ? <ChevronRight className="h-3.5 w-3.5 shrink-0" /> : <ChevronDown className="h-3.5 w-3.5 shrink-0" />}
          <span className="truncate rounded border border-[#30363d] bg-[#0d1117] px-1.5 py-0.5 font-mono text-[11px] font-medium lowercase text-[#e6edf3]">{language || 'text'}</span>
          <span className="whitespace-nowrap tabular-nums">{t(lines === 1 ? 'artifactLine' : 'artifactLines').replace('{count}', String(lines))}</span>
        </button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={t(copied ? 'codeCopied' : 'copyCode')}
          className="h-7 gap-1.5 px-2 text-xs text-[#9da7b3] hover:bg-white/10 hover:text-[#e6edf3]"
          onClick={handleCopy}
        >
          {copied ? <Check className="h-3.5 w-3.5 text-success" /> : <Copy className="h-3.5 w-3.5" />}
          {t(copied ? 'artifactCopied' : 'artifactCopy')}
        </Button>
      </div>}

      {!isCollapsed && (
        <div className="overflow-x-auto">
          {!language || language === 'text' ? plain : (
            <ErrorBoundary fallback={plain}>
              <Suspense fallback={plain}>
                <HighlightedCode language={language} value={value} />
              </Suspense>
            </ErrorBoundary>
          )}
        </div>
      )}
    </div>
  )
}
