/** The browser only talks to this app's same-origin gateway. */
export type Chat = {
  id: number
  name: string
  created_at?: string
  last_activity_at?: string
}

type Data = Record<string, unknown>
type StageMeta = { latency_seconds?: number; error?: string | null }

export type MessageMeta = Data & {
  bert?: StageMeta & { intent?: string }
  mapper?: StageMeta & { mapping?: Data; ref_date?: string }
  api?: StageMeta & { endpoint?: string; status_code?: number; cancelled?: boolean }
  llm?: StageMeta
}

export type Message = {
  role: 'user' | 'assistant' | 'system'
  content: string
  meta?: MessageMeta | null
  created_at?: string
  id?: number
}

export type PhaseName = 'bert' | 'mapper' | 'api' | 'llm'
export type Phase = { phase: PhaseName; request: Data; response: Data; ms: number }
export type Confirmation = { token: string; endpoint: string; body: Data; destination?: string; preview?: string }
export type AskEvent =
  | { type: 'status'; phase: PhaseName }
  | ({ type: 'phase' } & Phase)
  | { type: 'delta'; text: string }
  | { type: 'done'; message: Message }
  | { type: 'error'; message: string }
  | ({ type: 'confirm' } & Confirmation)

export type OverviewItem = {
  id: string
  title: string
  status: string
  url: string | null
  start?: string | null
  end?: string | null
}
export type Overview = Record<'jira' | 'github' | 'calendar', OverviewItem[] | null>
export type BertTraining = { prompt: string; label: string }
export type MapperTraining = { ref_date: string; intent: string; prompt: string; target: Data }
export type TrainingResult = { id: string | number | null }

function object(value: unknown): value is Data {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isMessage(value: unknown): value is Message {
  return (
    object(value) &&
    typeof value.role === 'string' &&
    ['user', 'assistant', 'system'].includes(value.role) &&
    typeof value.content === 'string' &&
    (value.meta == null || object(value.meta)) &&
    (value.created_at == null || typeof value.created_at === 'string')
  )
}

function isChat(value: unknown): value is Chat {
  return (
    object(value) &&
    Number.isSafeInteger(value.id) &&
    typeof value.name === 'string' &&
    (value.created_at == null || typeof value.created_at === 'string') &&
    (value.last_activity_at == null || typeof value.last_activity_at === 'string')
  )
}

function isOverview(value: unknown): value is Overview {
  return (
    object(value) &&
    ['jira', 'github', 'calendar'].every((key) => {
      const items = value[key]
      return (
        items === null ||
        (Array.isArray(items) &&
          items.every(
            (item) =>
              object(item) &&
              typeof item.id === 'string' &&
              typeof item.title === 'string' &&
              typeof item.status === 'string' &&
              (item.start == null || typeof item.start === 'string') &&
              (item.end == null || typeof item.end === 'string') &&
              (item.url === null || (typeof item.url === 'string' && item.url.startsWith('https://'))),
          ))
      )
    })
  )
}

function isResult(value: unknown): value is TrainingResult {
  return object(value) && (value.id === null || typeof value.id === 'string' || typeof value.id === 'number')
}

function isEvent(value: unknown): value is AskEvent {
  if (!object(value)) return false
  switch (value.type) {
    case 'status':
    case 'phase':
      return (
        typeof value.phase === 'string' &&
        ['bert', 'mapper', 'api', 'llm'].includes(value.phase) &&
        (value.type === 'status' ||
          (object(value.request) && object(value.response) && Number.isFinite(value.ms)))
      )
    case 'delta':
      return typeof value.text === 'string'
    case 'error':
      return typeof value.message === 'string' && !!value.message.trim()
    case 'done':
      return isMessage(value.message) && value.message.role === 'assistant'
    case 'confirm':
      return (
        typeof value.token === 'string' &&
        !!value.token &&
        typeof value.endpoint === 'string' &&
        !!value.endpoint &&
        (value.destination === undefined || typeof value.destination === 'string') &&
        object(value.body)
      )
    default:
      return false
  }
}

function eventFromLine(line: string): AskEvent {
  let event: unknown
  try {
    event = JSON.parse(line)
  } catch {
    /* Do not expose malformed payloads. */
  }
  if (!isEvent(event)) throw new Error('The assistant sent an invalid stream event.')
  return event
}

/** Decode chunks incrementally, including split UTF-8 characters and a final line without LF. */
export async function* parseNDJSON(body: ReadableStream<Uint8Array>): AsyncGenerator<AskEvent> {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let buffer = ''
  try {
    while (true) {
      let done: boolean
      try {
        const chunk = await reader.read()
        done = chunk.done
        const fragment = decoder.decode(chunk.value, { stream: !done })
        buffer += fragment
        if (!done && !fragment.includes('\n')) continue
      } catch {
        throw new Error('The connection to the assistant was interrupted.')
      }
      const lines = buffer.split('\n')
      buffer = done ? '' : lines.pop()!
      for (const line of lines) {
        if (!line.trim()) continue
        const event = eventFromLine(line)
        yield event
        if (event.type === 'done' || event.type === 'confirm' || event.type === 'error') return
      }
      if (done) throw new Error('The assistant stopped before completing the response.')
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export type RequestScope = { userId: string; revision?: string }
export function scopedHeaders(scope?: RequestScope): Record<string, string> {
  const headers: Record<string, string> = {}
  if (scope) headers['X-Workspace-User'] = scope.userId
  if (scope?.revision) headers['X-Connections-Revision'] = scope.revision
  return headers
}

export async function request(
  path: string,
  method: string,
  data?: Data,
  signal?: AbortSignal,
  scope?: RequestScope,
) {
  let response: Response
  try {
    response = await fetch('/api' + path, {
      method,
      signal,
      mode: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
      headers: {
        ...scopedHeaders(scope),
        ...(data !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body: data === undefined ? undefined : JSON.stringify(data),
    })
  } catch {
    throw new Error('Could not reach the workspace. Check your connection.')
  }
  if (signal?.aborted) throw new DOMException('Request cancelled', 'AbortError')
  if (response.status === 401) window.dispatchEvent(new Event('workspace:unauthorized'))
  if (response.status === 409 && scope?.revision)
    window.dispatchEvent(new Event('workspace:connections-conflict'))
  if (!response.ok) {
    const error: unknown = await response.json().catch(() => null)
    if (object(error) && typeof error.detail === 'string' && error.detail.trim()) {
      throw new Error(error.detail)
    }
    throw new Error('The workspace request failed (HTTP ' + response.status + ').')
  }
  return response
}

async function json<T>(
  path: string,
  valid: (value: unknown) => value is T,
  method = 'GET',
  body?: Data,
  signal?: AbortSignal,
  scope?: RequestScope,
): Promise<T> {
  const response = await request(path, method, body, signal, scope)
  const value: unknown = await response.json().catch(() => null)
  if (!valid(value)) throw new Error('The workspace returned an unexpected response.')
  return value
}

export const getChats = (signal: AbortSignal, scope?: RequestScope) =>
  json('/chats', (v): v is Chat[] => Array.isArray(v) && v.every(isChat), 'GET', undefined, signal, scope)
export const getMessages = (id: number, signal: AbortSignal, scope?: RequestScope) =>
  json(
    '/chats/' + id + '/messages',
    (v): v is Message[] => Array.isArray(v) && v.every(isMessage),
    'GET',
    undefined,
    signal,
    scope,
  )
export const getOverview = (signal: AbortSignal, scope?: RequestScope) =>
  json('/overview', isOverview, 'GET', undefined, signal, scope)
export const createChat = (name: string, signal: AbortSignal, scope?: RequestScope) =>
  json('/chats', isChat, 'POST', { name }, signal, scope)
export const renameChat = (id: number, name: string, signal: AbortSignal, scope?: RequestScope) =>
  json('/chats/' + id, isChat, 'PATCH', { name }, signal, scope)
export const deleteChat = async (id: number, signal: AbortSignal, scope?: RequestScope) => {
  await request('/chats/' + id, 'DELETE', undefined, signal, scope)
}

export async function* streamChat(
  id: number,
  input: { prompt: string; shortcut?: keyof Overview } | { token: string; approve: boolean },
  signal: AbortSignal,
  scope?: RequestScope,
) {
  const action = 'prompt' in input ? '/ask' : '/confirm'
  const response = await request('/chats/' + id + action, 'POST', input, signal, scope)
  if (!response.body) throw new Error('The assistant returned an empty stream.')
  yield* parseNDJSON(response.body)
}

export const trainBert = (data: BertTraining, scope?: RequestScope) =>
  json('/training/bert', isResult, 'POST', data, undefined, scope)
export const trainMapper = (data: MapperTraining, scope?: RequestScope) =>
  json('/training/mapper', isResult, 'POST', data, undefined, scope)
