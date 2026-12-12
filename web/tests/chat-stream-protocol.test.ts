import { test } from 'node:test'
import * as assert from 'node:assert/strict'

import {
  createLegacyChatStreamState,
  consumeLegacyChatStreamChunk,
  consumeSseChatStreamChunk,
} from '../lib/chatStreamProtocol'

test('buffers partial legacy chat stream lines across chunks', () => {
  const state = createLegacyChatStreamState()

  const first = consumeLegacyChatStreamChunk(
    state,
    '0:{"type":"text","data":{"content":"Par',
  )
  const second = consumeLegacyChatStreamChunk(
    state,
    'is"}}\n0:{"type":"done","data":{}}\n',
  )

  assert.deepEqual(first, [])
  assert.deepEqual(second.map((event) => event.type), ['text', 'done'])
  assert.equal(second[0]?.data?.content, 'Paris')
})

test('replays SSE frames split across network chunks and ignores retry and heartbeat frames', () => {
  const state = createLegacyChatStreamState()
  const first = consumeSseChatStreamChunk(
    state,
    'retry: 2000\r\n\r\n: keepalive\r\n\r\nid: 3\r\nevent: completion\r\ndata: {"type":"completion","data":{"content":"re',
  )
  const second = consumeSseChatStreamChunk(
    state,
    'port"}}\r\n\r\nid: 4\nevent: done\ndata: {"thread_id":"thread_id"}\n\n',
  )
  assert.deepEqual(first, [])
  assert.deepEqual(second, [
    { id: 3, type: 'completion', data: { content: 'report' } },
    { id: 4, type: 'done', data: { thread_id: 'thread_id' } },
  ])
})

test('ignores blank legacy chat stream lines', () => {
  const state = createLegacyChatStreamState()
  const events = consumeLegacyChatStreamChunk(
    state,
    '\n0:{"type":"status","data":{"text":"working"}}\n\n',
  )

  assert.deepEqual(events.map((event) => event.type), ['status'])
  assert.equal(events[0]?.data?.text, 'working')
})

test('handles split CRLF, multiline data, heartbeat and an unterminated final frame', () => {
  const text = ': heartbeat\r\n\r\nid: 5\r\nevent: text\r\ndata: {\r\ndata: "content":"研究"}\r\n\r\n' +
    'id: 6\nevent: done\ndata: {}'
  for (let size = 1; size <= text.length; size++) {
    const state = createLegacyChatStreamState()
    const events = []
    for (let i = 0; i < text.length; i += size) {
      events.push(...consumeSseChatStreamChunk(state, text.slice(i, i + size)))
    }
    events.push(...consumeSseChatStreamChunk(state, '', { flush: true }))
    assert.deepEqual(events, [
      { id: 5, type: 'text', data: { content: '研究' } },
      { id: 6, type: 'done', data: {} },
    ])
    assert.deepEqual(consumeSseChatStreamChunk(state, '', { flush: true }), [])
  }
})

test('reassembles a fragmented screenshot and flushes an adjacent legacy event once', () => {
  const image = 'ABCD'.repeat(65536)
  const state = createLegacyChatStreamState()
  const text = '0:{"type":"screenshot","data":{"image":"' + image + '"}}\r\n0:{"type":"done","data":{}}'
  const events = []
  for (let i = 0; i < text.length; i += 511) {
    events.push(...consumeLegacyChatStreamChunk(state, text.slice(i, i + 511)))
  }
  events.push(...consumeLegacyChatStreamChunk(state, '', { flush: true }))
  assert.deepEqual(events, [{ type: 'screenshot', data: { image } }, { type: 'done', data: {} }])
})
