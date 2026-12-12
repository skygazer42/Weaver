'use client'

import React, { memo } from 'react'
import dynamic from 'next/dynamic'
import { Loader2 } from 'lucide-react'
import ReactMarkdown, { defaultUrlTransform } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import { ErrorBoundary } from 'react-error-boundary'
import type { MessageSource } from '@/types/chat'
import type { StudioSource } from '@/lib/researchStudio'
import { getArtifactDownloadUrl } from '@/lib/api'
import { DataTableView } from './DataTableView'
import { CodeBlock } from './message/CodeBlock'
import { CitationBadge } from './message/CitationBadge'

// Lazy load MermaidBlock as it's a heavy dependency
const MermaidBlock = dynamic(() => import('./MermaidBlock').then(mod => mod.MermaidBlock), {
    loading: () => (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-border/70 bg-surface-subtle py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            <span>Loading visualization...</span>
        </div>
    ),
    ssr: false
})

function ErrorFallback({ error }: { error: Error }) {
    return (
        <div className="rounded-lg border border-destructive-border bg-destructive-surface p-4 text-xs text-destructive">
            <p className="font-semibold">Visualization Error</p>
            <pre className="mt-1 opacity-70">{error.message}</pre>
        </div>
    )
}

// Keep code and table state when surrounding chat controls rerender.
export default memo(function MarkdownContent({ content, workspaceId, sources, onCitationClick }: {
  content: string
  workspaceId?: string
  sources?: readonly (StudioSource | MessageSource)[]
  onCitationClick?: (sourceIndex: number) => void
}) {
  const withCitations = (children: React.ReactNode) => React.Children.map(children, child =>
    typeof child === 'string' ? child.split(/(\[\d+\])/g).map((part, i) => {
      const match = /^\[(\d+)\]$/.exec(part)
      return match ? <CitationBadge key={i} num={match[1]} sources={sources} onCitationClick={onCitationClick} /> : part
    }) : child)
  return (
    <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        disallowedElements={workspaceId ? ['img'] : undefined}
        urlTransform={(url) => workspaceId && url.startsWith('/api/workspaces/' + workspaceId + '/')
            ? getArtifactDownloadUrl(url) ?? ''
            : defaultUrlTransform(url)}
        components={{
            pre: ({children}) => <>{children}</>,
            p: ({node, children, ...props}) => (
                 <p className="mb-2 last:mb-0 leading-7" {...props}>
                    {withCitations(children)}
                 </p>
            ),
            li: ({ node, children, ...props }) => <li {...props}>{withCitations(children)}</li>,
            td: ({ node, children, ...props }) => <td {...props}>{withCitations(children)}</td>,
            strong: ({ node, children, ...props }) => <strong {...props}>{withCitations(children)}</strong>,
            em: ({ node, children, ...props }) => <em {...props}>{withCitations(children)}</em>,
            code: ({node, className, children, ...props}: any) => {
                const match = /language-(\w+)/.exec(className || '')
                const isInline = !match && !String(children).includes('\n')
                const content = String(children).replace(/\n$/, '')

                // Check for Mermaid
                if (match && match[1] === 'mermaid') {
                    return (
                        <ErrorBoundary FallbackComponent={ErrorFallback}>
                            <MermaidBlock code={content} />
                        </ErrorBoundary>
                    )
                }

                // Check for JSON/CSV
                if (match && (match[1] === 'json' || match[1] === 'csv')) {
                    return (
                        <div className="flex flex-col gap-2">
                            <ErrorBoundary FallbackComponent={() => null}>
                                <DataTableView data={content} type={match[1] as 'json'|'csv'} />
                            </ErrorBoundary>
                            <CodeBlock language={match[1]} value={content} />
                        </div>
                    )
                }

                if (isInline) {
                   return (
                        <code className="whitespace-pre-wrap break-words font-mono" {...props}>
                            {children}
                        </code>
                   )
                }

                return (
                    <CodeBlock language={match ? match[1] : 'text'} value={content} />
                )
            },
            a: ({node, ...props}) => (
                <a className="font-medium text-primary underline underline-offset-4 hover:text-primary/80" {...props} />
            )
        }}
    >
      {content}
    </ReactMarkdown>
  )
})
