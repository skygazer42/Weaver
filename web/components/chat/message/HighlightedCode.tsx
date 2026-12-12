import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { oneDark } from 'react-syntax-highlighter/dist/esm/styles/prism'

const wrap = { whiteSpace: 'pre-wrap', wordBreak: 'normal', overflowWrap: 'anywhere' } as const

export default function HighlightedCode({ language, value }: { language: string, value: string }) {
  return (
    <SyntaxHighlighter
      language={language.toLowerCase()}
      style={oneDark}
      customStyle={{
        ...wrap, margin: 0, padding: '1rem', background: 'transparent', fontSize: '13px',
        lineHeight: '1.7', fontFamily: 'var(--font-mono), ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
      }}
      codeTagProps={{ style: wrap }}
      PreTag="div"
    >
      {value}
    </SyntaxHighlighter>
  )
}
