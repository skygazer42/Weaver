export interface LegacyChatStreamEvent {
  id?: number
  type: string
  data: any
}

export interface LegacyChatStreamState {
  fragments: string[]
  frame: string[]
}

interface ConsumeLegacyChatStreamOptions {
  flush?: boolean
}

export function createLegacyChatStreamState(): LegacyChatStreamState {
  return { fragments: [], frame: [] }
}

// A screenshot or report can span hundreds of reads. Scan only the new bytes
// and join an unfinished line once, including when CR and LF arrive separately.
function consumeLines(
  { fragments }: LegacyChatStreamState,
  chunk: string,
  flush: boolean,
  emit: (line: string) => void,
) {
  let start = 0
  for (let end = chunk.indexOf('\n'); end !== -1; end = chunk.indexOf('\n', start)) {
    let line = chunk.slice(start, end)
    if (fragments.length) {
      fragments.push(line)
      line = fragments.join('')
      fragments.length = 0
    }
    emit(line.endsWith('\r') ? line.slice(0, -1) : line)
    start = end + 1
  }
  if (start < chunk.length) fragments.push(chunk.slice(start))
  if (flush && fragments.length) {
    const line = fragments.join('')
    fragments.length = 0
    emit(line)
  }
}

export function consumeLegacyChatStreamChunk(
  state: LegacyChatStreamState,
  chunk: string,
  options: ConsumeLegacyChatStreamOptions = {},
): LegacyChatStreamEvent[] {
  const events: LegacyChatStreamEvent[] = []
  consumeLines(state, chunk, !!options.flush, rawLine => {
    const line = rawLine.trim()
    if (!line.startsWith('0:')) return

    try {
      const event = JSON.parse(line.slice(2)) as LegacyChatStreamEvent
      if (event?.type) {
        events.push(event)
      }
    } catch (error) {
      console.error('Error parsing stream line:', error)
    }
  })

  return events
}

export function consumeSseChatStreamChunk(
  state: LegacyChatStreamState,
  chunk: string,
  options: ConsumeLegacyChatStreamOptions = {},
): LegacyChatStreamEvent[] {
  const events: LegacyChatStreamEvent[] = []
  const lines = state.frame
  function emitFrame() {
    if (!lines.length) return
    const id = Number(lines.find((line) => line.startsWith('id:'))?.slice(3).trim())
    const type = lines.find((line) => line.startsWith('event:'))?.slice(6).trim()
    const data = lines.filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).replace(/^ /, '')).join('\n')
    lines.length = 0
    if (!data) return
    const payload = JSON.parse(data)
    const event = payload?.type ? payload : type ? { type, data: payload } : null
    if (event) events.push(Number.isSafeInteger(id) && id > 0 ? { ...event, id } : event)
  }
  consumeLines(state, chunk, !!options.flush, line => {
    if (line) lines.push(line)
    else emitFrame()
  })
  if (options.flush) emitFrame()
  return events
}
