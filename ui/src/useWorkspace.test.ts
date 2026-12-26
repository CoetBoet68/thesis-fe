// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { StrictMode } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { useWorkspace } from './useWorkspace'

const older = { id: 1, name: 'Older', created_at: '2026-01-02T00:00:00Z' }
const newer = { id: 2, name: 'Newer', last_activity_at: '2026-01-03T00:00:00Z' }
const summary = { jira: [], github: null, calendar: [] }
const done = { type: 'done', message: { role: 'assistant', content: 'Final answer' } }
const line = (event: unknown) => JSON.stringify(event) + '\n'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function pending() {
  let resolve!: (response: Response) => void
  const promise = new Promise<Response>((accept) => {
    resolve = accept
  })
  return { promise, resolve }
}

async function setup(respond: (path: string) => Response | Promise<Response>) {
  const calls: { path: string; data?: unknown }[] = []
  vi.stubGlobal('fetch', (url: string, init: RequestInit) => {
    const path = init.method + ' ' + url
    calls.push({ path, data: init.body ? JSON.parse(String(init.body)) : undefined })
    if (path === 'GET /api/chats') return Response.json([older, newer])
    if (path === 'GET /api/overview') return Response.json(summary)
    return respond(path)
  })
  const { result } = renderHook(() => useWorkspace(true, 'alex', 'version-1'), { wrapper: StrictMode })
  await waitFor(() => expect(result.current.loadingChats || result.current.loadingOverview).toBe(false))
  return { result, calls }
}

it('opens a blank workspace, orders recent history and never creates empty chats', async () => {
  const { result, calls } = await setup(() => Response.json([]))
  expect(result.current.chats).toEqual([newer, older])
  expect(result.current.activeChat).toBeNull()
  expect(result.current.overview).toEqual(summary)
  await act(async () => {
    await result.current.newChat()
    await result.current.newChat()
    expect(await result.current.send('  ')).toBe(false)
  })
  expect(calls.map((call) => call.path)).toEqual(['GET /api/chats', 'GET /api/overview'])
})

it('rejects stale reads after switching chats or starting a draft', async () => {
  const first = pending()
  const { result } = await setup((path) =>
    path.includes('/1/') ? first.promise : Response.json([{ role: 'user', content: 'Newer message' }]),
  )
  await act(async () => {
    const olderRead = result.current.selectChat(1)
    await result.current.selectChat(2)
    first.resolve(Response.json([{ role: 'assistant', content: 'Stale content' }]))
    expect(await olderRead).toBe(false)
  })
  expect(result.current.activeChat?.id).toBe(2)
  expect(result.current.messages).toEqual([{ role: 'user', content: 'Newer message' }])
  await act(async () => {
    await result.current.newChat()
  })
  expect(result.current.messages).toEqual([])
})

it('prevents duplicate writes and navigation, streams deltas and replaces them on done', async () => {
  let push!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      push = controller
    },
  })
  const { result, calls } = await setup((path) =>
    path === 'POST /api/chats' ? Response.json({ id: 3, name: 'Question' }) : new Response(body),
  )
  let request!: Promise<boolean>
  await act(async () => {
    request = result.current.send(' Question ')
    expect(await result.current.send('duplicate')).toBe(false)
    expect(await result.current.newChat()).toBe(false)
    expect(await result.current.selectChat(2)).toBe(false)
    push.enqueue(
      new TextEncoder().encode(
        line({ type: 'status', phase: 'llm' }) + line({ type: 'delta', text: 'Partial' }),
      ),
    )
  })
  expect(result.current.busy).toBe(true)
  expect(result.current.status).toBe('llm')
  expect(result.current.messages.map((m) => m.content)).toEqual(['Question', 'Partial'])
  await act(async () => {
    push.enqueue(new TextEncoder().encode(line(done)))
    push.close()
    expect(await request).toBe(true)
  })
  expect(result.current.messages.map((m) => m.content)).toEqual(['Question', 'Final answer'])
  expect(result.current.status).toBeNull()
  expect(result.current.busy).toBe(false)
  expect(calls.filter((c) => c.path.startsWith('POST'))).toEqual([
    { path: 'POST /api/chats', data: { name: 'Question' } },
    { path: 'POST /api/chats/3/ask', data: { prompt: 'Question' } },
  ])
})

it.each([true, false])('waits for one explicit confirmation (approve=%s)', async (approve) => {
  const phase = { phase: 'mapper', request: {}, response: {}, ms: 35 }
  const confirmation = { endpoint: '/example', token: 'example', body: { title: 'Review' } }
  const { result, calls } = await setup((path) => {
    if (path.endsWith('/messages')) return Response.json([])
    if (path.endsWith('/ask'))
      return new Response(line({ type: 'phase', ...phase }) + line({ type: 'confirm', ...confirmation }))
    return new Response(line(done))
  })
  await act(async () => {
    await result.current.selectChat(2)
    await result.current.send('Create task')
  })
  expect(result.current.confirmation).toEqual(confirmation)
  expect(result.current.busy).toBe(false)
  expect(calls.filter((c) => c.path.endsWith('/confirm'))).toHaveLength(0)
  await act(async () => {
    expect(await result.current.newChat()).toBe(false)
    expect(await result.current.send('Second')).toBe(false)
    const approved = result.current.confirm(approve)
    expect(await result.current.confirm(!approve)).toBe(false)
    expect(await approved).toBe(true)
  })
  expect(result.current.confirmation).toBeNull()
  expect(result.current.phases).toEqual([phase])
  expect(result.current.messages.map((m) => m.content)).toEqual(['Create task', 'Final answer'])
  expect(calls.filter((c) => c.path.endsWith('/confirm'))).toEqual([
    { path: 'POST /api/chats/2/confirm', data: { token: 'example', approve } },
  ])
})

it('recovers persisted history after a stream failure without retrying the question', async () => {
  const saved = [{ role: 'user', content: 'Question' }]
  let reads = 0
  const { result, calls } = await setup((path) =>
    path.endsWith('/messages')
      ? Response.json(reads++ ? saved : [])
      : new Response(
          line({ type: 'delta', text: 'Incomplete' }) +
            line({ type: 'error', message: 'No access to integration.' }),
        ),
  )
  await act(async () => {
    await result.current.selectChat(1)
    expect(await result.current.send('Question')).toBe(false)
  })
  expect(result.current.messages).toEqual(saved)
  expect(result.current.error).toBe('No access to integration.')
  expect(calls.filter((c) => c.path.endsWith('/ask'))).toHaveLength(1)
  act(() => result.current.dismissError())
  expect(result.current.error).toBeNull()
})

it('applies rename and delete to the selected chat after success', async () => {
  const { result } = await setup((path) => {
    if (path.startsWith('PATCH')) return Response.json({ ...older, name: 'Renamed' })
    if (path.startsWith('DELETE')) return new Response(null, { status: 204 })
    return Response.json([{ role: 'assistant', content: 'Hello' }])
  })
  await act(async () => {
    await result.current.selectChat(1)
    await result.current.renameChat(1, 'Renamed')
  })
  expect(result.current.activeChat?.name).toBe('Renamed')
  await act(async () => {
    await result.current.deleteChat(1)
  })
  expect(result.current.chats).toEqual([newer])
  expect(result.current.activeChat).toBeNull()
  expect(result.current.messages).toEqual([])
})

it('keeps the most recent overview when an earlier request resolves late', async () => {
  const { result } = await setup(() => Response.json([]))
  const first = pending()
  const fresh = { jira: null, github: [], calendar: null }
  vi.stubGlobal(
    'fetch',
    vi.fn().mockReturnValueOnce(first.promise).mockResolvedValueOnce(Response.json(fresh)),
  )
  await act(async () => {
    const old = result.current.refreshOverview()
    expect(await result.current.refreshOverview()).toBe(true)
    first.resolve(Response.json(summary))
    expect(await old).toBe(false)
  })
  expect(result.current.overview).toEqual(fresh)
  expect(result.current.loadingOverview).toBe(false)
})

it('prevents posting into a chat with unavailable history', async () => {
  const { result, calls } = await setup(() => Response.json({ detail: 'Chat not found.' }, { status: 404 }))
  await act(async () => {
    expect(await result.current.selectChat(1)).toBe(false)
    expect(await result.current.send('Question')).toBe(false)
  })
  expect(result.current.error).toMatch(/Reopen this chat/)
  expect(calls.some((c) => c.path.startsWith('POST'))).toBe(false)
})

it('never reuses confirmation after a dropped approval response', async () => {
  const { result, calls } = await setup((path) => {
    if (path.endsWith('/messages')) return Response.json([])
    if (path.endsWith('/ask')) {
      return new Response(line({ type: 'confirm', token: 'example', endpoint: '/example', body: {} }))
    }
    return new Response(line({ type: 'status', phase: 'api' }))
  })
  await act(async () => {
    await result.current.selectChat(1)
    await result.current.send('Change title')
    expect(await result.current.confirm(true)).toBe(false)
    expect(await result.current.confirm(true)).toBe(false)
  })
  expect(result.current.confirmation).toBeNull()
  expect(result.current.error).toMatch(/Check the provider/)
  expect(calls.filter((c) => c.path.endsWith('/confirm'))).toHaveLength(1)
})
