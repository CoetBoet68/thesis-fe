import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode } from 'react'
import { afterAll, afterEach, beforeAll, expect, it, vi } from 'vitest'
import App from './App'
import type { AskEvent, Overview } from './api'

// jsdom has <dialog> but currently omits its modal methods.
const dialog = HTMLDialogElement.prototype
const needsDialog = typeof dialog.showModal !== 'function'
const unexpected: string[] = []
beforeAll(() => {
  if (needsDialog)
    Object.assign(dialog, {
      showModal(this: HTMLDialogElement) {
        this.open = true
      },
      close(this: HTMLDialogElement) {
        this.open = false
      },
    })
})
afterAll(() => {
  if (needsDialog) {
    Reflect.deleteProperty(dialog, 'showModal')
    Reflect.deleteProperty(dialog, 'close')
  }
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  expect(unexpected.splice(0)).toEqual([])
})

function stream(...events: AskEvent[]) {
  return new Response(events.map((event) => JSON.stringify(event) + '\n').join(''), {
    headers: { 'Content-Type': 'application/x-ndjson' },
  })
}

const empty: Overview = { jira: [], github: [], calendar: [] }
const chats = [
  { id: 8, name: 'Sprint planning' },
  { id: 9, name: 'Release notes' },
]
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const message = () => screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Message' })

async function workspace(routes: Record<string, () => Response> = {}, owner = true) {
  const calls: { route: string; body: unknown }[] = []
  const handlers: Record<string, () => Response> = {
    'GET /api/chats': () => Response.json(chats),
    'GET /api/overview': () => Response.json(empty),
    'GET /api/chats/8/messages': () => Response.json([]),
    ...routes,
  }
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const route = init.method + ' ' + url
    calls.push({ route, body: init.body ? JSON.parse(String(init.body)) : undefined })
    if (!handlers[route]) {
      unexpected.push(route)
      return new Response(null, { status: 404 })
    }
    return handlers[route]()
  })
  const user = userEvent.setup()
  render(
    <StrictMode>
      <App
        user={{
          id: '123',
          name: 'Alex James',
          email: 'alex@example.org',
          is_owner: owner,
          has_password: true,
        }}
        signOut={vi.fn()}
      />
    </StrictMode>,
  )
  await screen.findByRole('button', { name: 'Sprint planning' })
  return { user, calls, changes: () => calls.filter(({ route }) => !route.startsWith('GET ')) }
}

it('filters history, renames the selected chat, and requires a separate deletion decision', async () => {
  const { user, changes } = await workspace({
    'PATCH /api/chats/8': () => Response.json({ id: 8, name: 'Roadmap' }),
    'DELETE /api/chats/8': () => new Response(null, { status: 204 }),
  })
  const search = screen.getByRole('searchbox', { name: 'Search chats' })
  await user.type(search, 'SPRINT')
  expect(screen.queryByRole('button', { name: 'Release notes' })).toBeNull()
  await user.click(button('Sprint planning'))
  await screen.findByText('Send a message to get started.')
  await user.click(button('Manage Sprint planning'))
  const name = screen.getByRole('textbox', { name: 'Chat name' })
  await user.clear(name)
  expect(button('Save name').hasAttribute('disabled')).toBe(true)
  await user.type(name, 'Roadmap')
  await user.click(button('Save name'))
  await screen.findByRole('button', { name: 'Manage Roadmap' })
  expect(within(screen.getByRole('main')).getByRole('button', { name: 'Roadmap' })).toBeTruthy()
  await user.click(button('Manage Roadmap'))
  await user.click(button('Delete'))
  expect(screen.getByRole('dialog', { name: 'Delete chat?' }).textContent).toContain('Roadmap')
  await user.click(button('Cancel'))
  expect(changes()).toEqual([{ route: 'PATCH /api/chats/8', body: { name: 'Roadmap' } }])
  await user.click(button('Manage Roadmap'))
  await user.click(button('Delete'))
  await user.click(button('Delete chat'))
  await screen.findByRole('heading', { name: 'At a glance' })
  expect(screen.queryByRole('button', { name: 'Manage Roadmap' })).toBeNull()
  expect(changes().map((call) => call.route)).toEqual(['PATCH /api/chats/8', 'DELETE /api/chats/8'])
})

it('inserts a suggestion without submitting, preserves Shift+Enter, and sends once on Enter', async () => {
  const { user, changes } = await workspace({
    'POST /api/chats': () => Response.json({ id: 10, name: 'Review' }),
    'POST /api/chats/10/ask': () =>
      stream(
        { type: 'status', phase: 'llm' },
        { type: 'delta', text: 'Preparing' },
        { type: 'done', message: { role: 'assistant', content: '**Reviewed** ✅' } },
      ),
  })
  await user.click(button('Suggest Jira issues'))
  const suggestion = message().value
  expect(suggestion).toMatch(/Jira.*KAN/i)
  expect(document.activeElement).toBe(message())
  await user.keyboard('{Shift>}{Enter}{/Shift}Only mine')
  expect(message().value).toBe(suggestion + '\nOnly mine')
  expect(changes()).toEqual([])
  await user.keyboard('{Enter}')
  expect((await screen.findByText('Reviewed')).tagName).toBe('STRONG')
  expect(screen.queryByText('Preparing')).toBeNull()
  expect(changes()).toEqual([
    { route: 'POST /api/chats', body: { name: suggestion + ' Only mine' } },
    { route: 'POST /api/chats/10/ask', body: { prompt: suggestion + '\nOnly mine' } },
  ])
  expect(message().value).toBe('')
})

it('shows live progress, locks navigation, and replaces the partial reply on completion', async () => {
  let sender!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      sender = controller
    },
  })
  const send = (event: AskEvent) => sender.enqueue(new TextEncoder().encode(JSON.stringify(event) + '\n'))
  const { user, changes } = await workspace({ 'POST /api/chats/8/ask': () => new Response(body) })
  await user.click(button('Sprint planning'))
  await screen.findByText('Send a message to get started.')
  await user.type(message(), 'Any updates?{Enter}')
  await act(async () => {
    send({ type: 'status', phase: 'llm' })
    send({ type: 'delta', text: 'Still checking' })
  })
  expect((await screen.findByRole('status')).textContent).toContain('Writing a reply')
  expect(screen.getByText('Still checking')).toBeTruthy()
  expect(message().disabled).toBe(true)
  expect(button('Release notes').hasAttribute('disabled')).toBe(true)
  await act(async () => {
    send({ type: 'done', message: { role: 'assistant', content: 'All clear' } })
    sender.close()
  })
  await screen.findByText('All clear')
  expect(screen.queryByText('Still checking')).toBeNull()
  expect(screen.queryByRole('status')).toBeNull()
  expect(message().disabled).toBe(false)
  expect(changes()).toHaveLength(1)
})

it.each([true, false])(
  'keeps a proposed change pending until the user decides (approve=%s)',
  async (approve) => {
    const outcome = approve ? 'Created KAN-42' : 'Cancelled safely'
    const { user, changes, calls } = await workspace({
      'POST /api/chats/8/ask': () =>
        stream({
          type: 'confirm',
          endpoint: '/jira/issues:create',
          token: 'synthetic-once',
          body: { project: 'KAN', summary: 'Review accessibility' },
        }),
      'POST /api/chats/8/confirm': () =>
        stream({
          type: 'done',
          message: { role: 'assistant', content: outcome },
        }),
    })
    await user.click(button('Sprint planning'))
    await screen.findByText('Send a message to get started.')
    await user.type(message(), 'Create a task')
    await user.click(button('Send message'))
    const review = await screen.findByRole('region', { name: 'Review action' })
    expect(review.textContent).toContain('Create a Jira issue')
    expect(review.textContent).toContain('Review accessibility')
    expect(review.textContent).not.toContain('synthetic-once')
    expect(button('New chat').hasAttribute('disabled')).toBe(true)
    expect(screen.queryByRole('textbox', { name: 'Message' })).toBeNull()
    expect(changes().map((call) => call.route)).toEqual(['POST /api/chats/8/ask'])
    await user.click(within(review).getByRole('button', { name: approve ? 'Confirm and send' : 'Cancel' }))
    await screen.findByText(outcome)
    expect(screen.queryByRole('region', { name: 'Review action' })).toBeNull()
    expect(message().disabled).toBe(false)
    expect(changes().slice(1)).toEqual([
      { route: 'POST /api/chats/8/confirm', body: { token: 'synthetic-once', approve } },
    ])
    expect(calls.filter((call) => call.route === 'GET /api/overview')).toHaveLength(approve ? 2 : 1)
  },
)

it('renders trusted Markdown links while excluding active markup, unsafe links, and remote images', async () => {
  const { user } = await workspace({
    'GET /api/chats/8/messages': () =>
      Response.json([
        {
          role: 'assistant',
          content: [
            '[Read issue](https://example.test/ticket/8)',
            '[Unsafe](javascript:void%280%29)',
            '![tracker](https://example.test/pixel.png)',
            '<img src="https://example.test/hit" onerror="bad()">',
            '<script>bad()</script>',
          ].join('\n\n'),
        },
      ]),
  })
  await user.click(button('Sprint planning'))
  const link = await screen.findByRole('link', { name: 'Read issue' })
  expect(link.getAttribute('href')).toBe('https://example.test/ticket/8')
  expect(link.getAttribute('target')).toBe('_blank')
  expect(link.getAttribute('rel')?.split(' ')).toEqual(expect.arrayContaining(['noopener', 'noreferrer']))
  const thread = screen.getByRole('region', { name: 'Messages' })
  expect(within(thread).getAllByRole('link')).toHaveLength(1)
  expect(thread.querySelector('script, [onerror], img[src^="http"]')).toBeNull()
})

it('distinguishes empty feeds from unavailable feeds and restores results on retry', async () => {
  let data: Overview = { ...empty, github: null }
  const { user, changes } = await workspace({ 'GET /api/overview': () => Response.json(data) })
  await screen.findByText('No recent Jira tasks.')
  expect(screen.getByText('No events in the next seven days.')).toBeTruthy()
  const feed = within(screen.getByRole('group', { name: 'Work feed' }))
  await user.click(feed.getByRole('button', { name: /Pull requests/ }))
  expect(screen.getByText(/GitHub is unavailable/)).toBeTruthy()
  data = empty
  await user.click(button(/Try again/))
  await screen.findByText(/No open pull requests/)
  data = {
    jira: [{ id: 'KAN-8', title: 'Review scope', status: 'Open', url: null }],
    github: [
      {
        id: 'thesis-fe#1',
        title: 'Review UI',
        status: 'open',
        url: 'https://github.com/example/thesis-fe/pull/1',
      },
    ],
    calendar: [{ id: 'event', title: 'Writing day', status: 'confirmed', url: null, start: '2026-03-04' }],
  }
  await user.click(button('Refresh'))
  const link = await screen.findByRole('link', { name: /thesis-fe#1.*Review UI/ })
  expect(link.getAttribute('href')).toBe(data.github![0].url)
  expect(screen.getByText('All day')).toBeTruthy()
  await user.click(feed.getByRole('button', { name: /Jira issues/ }))
  expect(screen.getByText('KAN-8')).toBeTruthy()
  expect(screen.queryByText('Review UI')).toBeNull()
  expect(changes()).toEqual([])
})

it('preserves the draft when chat creation fails and allows dismissing the error', async () => {
  const { user, changes } = await workspace({
    'POST /api/chats': () => Response.json({ detail: 'History offline.' }, { status: 502 }),
  })
  await user.type(message(), 'Try later{Enter}')
  expect((await screen.findByRole('alert')).textContent).toContain('History offline.')
  await waitFor(() => expect(message().value).toBe('Try later'))
  await user.click(button('Dismiss error'))
  expect(screen.queryByRole('alert')).toBeNull()
  expect(changes().map((call) => call.route)).toEqual(['POST /api/chats'])
})

it.each([
  ['My schedule', 'calendar'],
  ['Jira issues', 'jira'],
  ['Pull requests', 'github'],
])('uses a direct read only for an unedited %s shortcut', async (name, shortcut) => {
  const { user, changes } = await workspace({
    'POST /api/chats': () => Response.json({ id: 11, name: 'Work' }),
    'POST /api/chats/11/ask': () =>
      stream({
        type: 'done',
        message: { role: 'assistant', content: 'Provider results', meta: { shortcut } },
      }),
  })
  await user.click(button('Suggest ' + name))
  const prompt = message().value
  expect(changes()).toEqual([])
  await user.click(button('Send message'))
  await screen.findByText('Live results at the time of this request')
  expect(changes().at(-1)).toEqual({ route: 'POST /api/chats/11/ask', body: { prompt, shortcut } })
})

it('uses the account name and opens the signed-in settings', async () => {
  const { user, changes } = await workspace()
  expect(button('Account settings').textContent).toBe('AJ')
  await user.click(button('Account settings'))
  expect(screen.getByRole('dialog').textContent).toContain('alex@example.org')
  expect(changes()).toEqual([])
})

it('does not request the owner overview or offer shared providers to members', async () => {
  const { calls } = await workspace({}, false)
  expect(screen.getByText('Private meeting notes')).toBeTruthy()
  expect(screen.queryByRole('switch')).toBeNull()
  expect(screen.queryByRole('button', { name: 'Suggest Jira issues' })).toBeNull()
  expect(calls.map((c) => c.route)).toEqual(['GET /api/chats'])
})
