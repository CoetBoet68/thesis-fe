import { afterEach, describe, expect, it, vi } from 'vitest'
import { parseNDJSON, trainBert, trainMapper, type AskEvent } from './api'

afterEach(() => vi.unstubAllGlobals())

async function decode(text: string) {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      // Split every UTF-8 code point, line delimiter and JSON token.
      for (const byte of new TextEncoder().encode(text)) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })
  const events: AskEvent[] = []
  for await (const event of parseNDJSON(stream)) events.push(event)
  return events
}

describe('assistant stream', () => {
  it('handles arbitrary byte boundaries, CRLF, Unicode and an unterminated final line', async () => {
    const events = [
      { type: 'status', phase: 'llm' },
      { type: 'phase', phase: 'llm', request: {}, response: {}, ms: 3 },
      { type: 'delta', text: 'Šį rytą 📆\n' },
      { type: 'done', message: { role: 'assistant', content: 'Šį rytą 📆\n' } },
    ]
    const raw = events.map((event) => JSON.stringify(event)).join('\r\n\n')
    await expect(decode(raw)).resolves.toEqual(events)
  })

  it.each([
    ['', /before completing/],
    ['{"type":"delta","text":"unfinished"}\n', /before completing/],
    ['<html>not an assistant</html>', /invalid stream event/],
    ['{"type":"status","phase":"unknown"}', /invalid stream event/],
    ['{"type":"done","message":{"role":"user","content":"unexpected"}}', /invalid stream event/],
    ['{"type":"confirm","endpoint":"missing-token","body":{}}', /invalid stream event/],
  ])('rejects invalid or incomplete data %s', async (raw, message) => {
    await expect(decode(raw)).rejects.toThrow(message)
  })

  it('treats confirmation and application errors as terminal', async () => {
    for (const event of [
      { type: 'error', message: 'Provider unavailable.' },
      { type: 'confirm', endpoint: '/example', token: 'example', body: {} },
    ]) {
      await expect(decode(JSON.stringify(event) + '\nextra')).resolves.toEqual([event])
    }
  })
})

it('only writes explicit training requests to the local gateway', async () => {
  const post = vi.fn(async () => Response.json({ id: 32 }))
  vi.stubGlobal('fetch', post)
  const bert = { prompt: 'List issues', label: 'list' }
  const mapper = { ref_date: '2026-03-01', intent: 'list', prompt: bert.prompt, target: { limit: 3 } }
  await expect(trainBert(bert)).resolves.toEqual({ id: 32 })
  await trainMapper(mapper)
  expect(post).toHaveBeenCalledTimes(2)
  for (const [service, body] of [
    ['bert', bert],
    ['mapper', mapper],
  ] as const) {
    expect(post).toHaveBeenCalledWith(
      '/api/training/' + service,
      expect.objectContaining({
        method: 'POST',
        mode: 'same-origin',
        redirect: 'error',
        body: JSON.stringify(body),
      }),
    )
  }
})

it('surfaces safe details only, without retrying a failed write', async () => {
  const post = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ detail: 'Invalid label.' }, { status: 422 }))
    .mockResolvedValueOnce(new Response('<p>internal error page</p>', { status: 502 }))
  vi.stubGlobal('fetch', post)
  const save = () => trainBert({ prompt: 'Hello', label: 'unknown' })
  await expect(save()).rejects.toThrow('Invalid label.')
  expect(post).toHaveBeenCalledTimes(1)
  await expect(save()).rejects.toThrow('The workspace request failed (HTTP 502).')
  expect(post).toHaveBeenCalledTimes(2)
})
