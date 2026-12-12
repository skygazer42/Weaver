// Run with Node 24 and a trusted copy of the previous chatStreamProtocol.ts.
import assert from 'node:assert/strict'
import { performance } from 'node:perf_hooks'
import { pathToFileURL } from 'node:url'
import * as current from '../lib/chatStreamProtocol.ts'

const previous = await import(pathToFileURL(process.argv[2]).href)
const runs = 7
const screenshot = { type: 'screenshot', data: { image: 'YWJj'.repeat(256 * 1024) } }
const text = Array.from({ length: 2000 }, (_, i) => ({ type: 'text', data: { content: '段落 ' + i } }))

function sample(parser, chunks, expected) {
  const events = []
  const start = performance.now()
  const state = parser.createLegacyChatStreamState()
  const decoder = new TextDecoder()
  for (const bytes of chunks) {
    const chunk = decoder.decode(bytes, { stream: true })
    events.push(...parser.consumeSseChatStreamChunk(state, chunk))
  }
  events.push(...parser.consumeSseChatStreamChunk(state, decoder.decode(), { flush: true }))
  const duration = performance.now() - start
  assert.deepEqual(events, expected)
  return duration
}

function summarize(times) {
  times.sort((a, b) => a - b)
  return { median: times[Math.floor(times.length / 2)], min: times[0], max: times.at(-1) }
}

function compare(payloads, chunkBytes) {
  const expected = payloads.map((payload, i) => ({ ...payload, id: i + 1 }))
  const bytes = Buffer.from(payloads.map((payload, i) =>
    'id: ' + (i + 1) + '\nevent: ' + payload.type + '\ndata: ' + JSON.stringify(payload) + '\n\n'
  ).join(''))
  const chunks = []
  for (let i = 0; i < bytes.length; i += chunkBytes) chunks.push(bytes.subarray(i, i + chunkBytes))
  const before = []
  const after = []
  for (let i = 0; i <= runs; i++) {
    const a = sample(previous, chunks, expected)
    const b = sample(current, chunks, expected)
    if (i > 0) {
      before.push(a)
      after.push(b)
    }
  }
  const oldMs = summarize(before)
  const newMs = summarize(after)
  console.log(JSON.stringify({
    type: payloads[0].type, bytes: bytes.length, events: expected.length, chunkBytes, runs,
    oldMs, newMs, speedup: oldMs.median / newMs.median,
  }))
}

compare(text, 1024)
for (const size of [16384, 4096, 1024]) compare([screenshot], size)
