import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode } from 'react'
import { afterAll, afterEach, beforeAll, expect, it, vi } from 'vitest'
import App from './App'
import type { AskEvent, Overview } from './api'
import type { LinkedAccount } from './useConnections'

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
  history.replaceState(null, '', '/')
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
  const requests: { route: string; headers: Headers }[] = []
  const handlers: Record<string, () => Response> = {
    'GET /api/chats': () => Response.json(chats),
    'GET /api/connections': () =>
      Response.json({
        revision: 'initial',
        providers: ['jira', 'github', 'calendar'].map((provider) => ({
          provider,
          configured: true,
          accounts: [
            {
              id: 'alex-' + provider,
              label: 'Alex',
              active: true,
              reconnect: false,
              target: { id: provider + '-target', label: 'Personal ' + provider },
            },
          ],
        })),
      }),
    'GET /api/overview': () => Response.json(empty),
    'GET /api/chats/8/messages': () => Response.json([]),
    ...routes,
  }
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const route = init.method + ' ' + url
    requests.push({ route, headers: new Headers(init.headers) })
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
  return { user, calls, requests, changes: () => calls.filter(({ route }) => !route.startsWith('GET ')) }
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
  expect(suggestion).toMatch(/Jira/i)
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
    const outcome = approve ? 'Created WEB-42' : 'Cancelled safely'
    const { user, changes, calls, requests } = await workspace({
      'POST /api/chats/8/ask': () =>
        stream({
          type: 'confirm',
          endpoint: '/jira/issues:create',
          token: 'synthetic-once',
          destination: 'Alex · Product backlog',
          body: { project: 'WEB', summary: 'Review accessibility' },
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
    expect(review.textContent).toContain('Alex · Product backlog')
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
    expect(revisions(requests, 'POST /api/chats/8/confirm')).toEqual(['initial'])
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
    jira: [{ id: 'WEB-8', title: 'Review scope', status: 'Open', url: null }],
    github: [
      {
        id: 'example/frontend#1',
        title: 'Review UI',
        status: 'open',
        url: 'https://github.com/example/frontend/pull/1',
      },
      {
        id: 'example/backend#1',
        title: 'Review API',
        status: 'open',
        url: 'https://github.com/example/backend/pull/1',
      },
    ],
    calendar: [{ id: 'event', title: 'Writing day', status: 'confirmed', url: null, start: '2026-03-04' }],
  }
  await user.click(button('Refresh'))
  const link = await screen.findByRole('link', { name: /frontend#1.*Review UI/ })
  expect(link.getAttribute('href')).toBe(data.github![0].url)
  expect(screen.getByRole('link', { name: /backend#1.*Review API/ }).getAttribute('href')).toBe(
    data.github![1].url,
  )
  expect(screen.getByText('All day')).toBeTruthy()
  await user.click(feed.getByRole('button', { name: /Jira issues/ }))
  expect(screen.getByText('WEB-8')).toBeTruthy()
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
  if (shortcut === 'github') expect(prompt).toContain('across all accessible repositories')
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

it.each([true, false])(
  'keeps unlinked profiles on private notes without provider defaults (owner=%s)',
  async (owner) => {
    const { calls, user } = await workspace({ 'GET /api/connections': () => linked('initial', []) }, owner)
    expect(await screen.findByText('Private meeting notes')).toBeTruthy()
    expect(!!screen.queryByRole('switch')).toBe(owner)
    expect(screen.queryByRole('button', { name: /Suggest/ })).toBeNull()
    expect(calls.map((c) => c.route).sort()).toEqual(['GET /api/chats', 'GET /api/connections'])
    await user.click(screen.getByTitle('GitHub connections'))
    expect(screen.getByText('No GitHub account linked.')).toBeTruthy()
    expect(screen.queryByText(/workspace defaults|project connection|use account/i)).toBeNull()
  },
)

const first = {
  id: 'a',
  label: 'Work',
  active: true,
  target: { id: 'org-install', label: 'team · All repositories' },
  reconnect: false,
}
const second = { id: 'b', label: 'Personal', active: false, target: null, reconnect: false }
function linked(revision = 'r1', accounts: LinkedAccount[] = [first, second]) {
  return Response.json({
    revision,
    providers: [
      {
        provider: 'github',
        configured: true,
        accounts,
        install_url: 'https://github.com/apps/it-assistant/installations/new',
      },
      { provider: 'jira', configured: true, accounts: [] },
      { provider: 'calendar', configured: false, accounts: [] },
    ],
  })
}
function row(name: string) {
  return within(screen.getByRole('region', { name }))
}
const revisions = (requests: { route: string; headers: Headers }[], route: string) =>
  requests
    .filter((request) => request.route === route)
    .map((request) => request.headers.get('X-Connections-Revision'))

it('refreshes GitHub installations and selects a space without a repository picker', async () => {
  let discover = 0
  const { user, changes, requests } = await workspace(
    {
      'GET /api/connections': () => linked(),
      'POST /api/connections/github/b/targets': () =>
        Response.json({
          targets: ++discover === 1 ? [] : [{ id: 'member-install', label: 'mine · Selected repositories' }],
        }),
      'POST /api/connections/github/b/select': () =>
        linked('r2', [
          { ...first, active: false, target: null },
          {
            ...second,
            active: true,
            target: { id: 'member-install', label: 'mine · Selected repositories' },
          },
        ]),
    },
    false,
  )
  expect(screen.queryByRole('switch')).toBeNull()
  expect(button('Suggest Pull requests')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Suggest Jira issues' })).toBeNull()
  await user.click(button('Account settings'))
  await user.click(button('Connections'))
  expect(screen.getByRole('link', { name: 'Install on GitHub' }).getAttribute('href')).toBe(
    'https://github.com/apps/it-assistant/installations/new',
  )
  expect(row('Work').getByText('Active')).toBeTruthy()
  expect(row('Work').getByText('team · All repositories')).toBeTruthy()
  expect(screen.getByText(/every repository you and the app can access/)).toBeTruthy()
  expect(screen.getByText(/Comment on owner\/repo#5/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: /(?:choose|change|use) repository/i })).toBeNull()
  await user.click(row('Personal').getByText('Choose GitHub space'))
  expect(await screen.findByText(/No GitHub spaces found/)).toBeTruthy()
  await user.click(button('Refresh list'))
  const picker = await screen.findByRole('combobox', { name: 'GitHub space' })
  expect(within(picker).getByRole('option', { name: 'mine · Selected repositories' })).toBeTruthy()
  await user.selectOptions(picker, 'member-install')
  await user.click(button('Use GitHub space'))
  await waitFor(() => expect(row('Personal').getByText('Active')).toBeTruthy())
  expect(row('Work').queryByText('Active')).toBeNull()
  expect(changes()).toEqual([
    { route: 'POST /api/connections/github/b/targets', body: {} },
    { route: 'POST /api/connections/github/b/targets', body: {} },
    { route: 'POST /api/connections/github/b/select', body: { target_id: 'member-install' } },
  ])
  expect(requests.every((item) => item.headers.get('X-Workspace-User') === '123')).toBe(true)
  expect(revisions(requests, 'GET /api/overview')).toEqual(['r1', 'r2'])
  expect(revisions(requests, 'POST /api/connections/github/b/select')).toEqual(['r1'])
  await user.click(button('Close dialog'))
  expect(screen.getByText('mine · Selected repositories')).toBeTruthy()
})

it('requires confirmation to disconnect, clears the overview and preserves the active chat', async () => {
  let deleted = false
  const { user, changes, requests } = await workspace(
    {
      'GET /api/connections': () => (deleted ? linked('r2', []) : linked('r1', [first])),
      'DELETE /api/connections/github/a': () => {
        deleted = true
        return new Response(null, { status: 204 })
      },
      'GET /api/chats/8/messages': () => Response.json([{ role: 'user', content: 'Saved conversation' }]),
    },
    false,
  )
  await user.click(button('Sprint planning'))
  await screen.findByText('Saved conversation')
  await user.click(screen.getByTitle('GitHub connections'))
  await user.click(button('Disconnect'))
  await user.click(button('Cancel'))
  expect(changes()).toEqual([])
  await user.click(button('Disconnect'))
  await user.click(button('Disconnect account'))
  await screen.findByText('No GitHub account linked.')
  await user.click(button('Close dialog'))
  expect(screen.getByText('Saved conversation')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Suggest Pull requests' })).toBeNull()
  expect(revisions(requests, 'DELETE /api/connections/github/a')).toEqual(['r1'])
  expect(changes()).toHaveLength(1)
})

it('rejects stale drafts after another tab switches and scopes the next ask to the new revision', async () => {
  let rev = 'r1'
  const { user, requests, changes } = await workspace(
    {
      'GET /api/connections': () => linked(rev),
      'POST /api/chats/8/ask': () =>
        stream({ type: 'done', message: { role: 'assistant', content: 'Current response' } }),
    },
    false,
  )
  await user.click(button('Sprint planning'))
  await screen.findByText('Send a message to get started.')
  await user.type(message(), 'private draft')
  await user.click(screen.getByTitle('GitHub connections'))
  expect(row('Work').getByText('Change GitHub space').hasAttribute('disabled')).toBe(true)
  expect(screen.getByText(/clear your draft/)).toBeTruthy()
  await user.click(button('Close dialog'))
  rev = 'r2'
  act(() => {
    window.dispatchEvent(new StorageEvent('storage', { key: 'workspace-connections-change', newValue: '1' }))
  })
  await screen.findByText(/previous draft was cleared/)
  expect(message().value).toBe('')
  expect(changes()).toHaveLength(0)
  await user.type(message(), 'New question{Enter}')
  await screen.findByText('Current response')
  expect(revisions(requests, 'POST /api/chats/8/ask')).toEqual(['r2'])
})

it('drops pending approval on another tab’s revision change without sending it', async () => {
  let rev = 'r1'
  const { user, changes } = await workspace(
    {
      'GET /api/connections': () => linked(rev),
      'POST /api/chats/8/ask': () =>
        stream({
          type: 'confirm',
          token: 'sample',
          endpoint: '/github/pulls/comments:create',
          destination: 'Work · team · All repositories',
          body: { owner: 'team', repo: 'core', pull_number: 5, body: 'OK' },
        }),
    },
    false,
  )
  await user.click(button('Sprint planning'))
  await screen.findByText('Send a message to get started.')
  await user.type(message(), 'Comment on team/core#5: OK{Enter}')
  await screen.findByText('Work · team · All repositories')
  const preview = within(screen.getByRole('region', { name: 'Review action' }))
  expect(preview.getByRole('link', { name: 'team/core#5' }).getAttribute('href')).toBe(
    'https://github.com/team/core/pull/5',
  )
  expect(preview.getByText('OK')).toBeTruthy()
  expect(button('Confirm and send').hasAttribute('disabled')).toBe(false)
  rev = 'r2'
  act(() => {
    window.dispatchEvent(new Event('focus'))
  })
  await waitFor(() => expect(screen.queryByText('Confirm and send')).toBeNull())
  expect(changes().map((call) => call.route)).toEqual(['POST /api/chats/8/ask'])
})

it('recovers once from a 409 and never retries a provider mutation automatically', async () => {
  let stale = false
  const { user, changes } = await workspace(
    {
      'GET /api/connections': () => (stale ? linked('r2', [second]) : linked()),
      'POST /api/connections/github/a/targets': () => {
        stale = true
        return Response.json({ detail: 'Selection changed.' }, { status: 409 })
      },
    },
    false,
  )
  await user.click(screen.getByTitle('GitHub connections'))
  await user.click(button('Change GitHub space'))
  await screen.findByText(/Review the current selection/)
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Work' })).toBeNull())
  expect(changes()).toHaveLength(1)
})

it('reopens the correct provider after authorization, strips callback fields, and handles unavailable services', async () => {
  history.replaceState(null, '', '/?keep=1&connection=jira&result=error')
  const { user, changes } = await workspace(
    {
      'GET /api/connections': () => linked(),
      'POST /api/connections/jira/start': () => Response.json({ url: 'https://malicious.invalid/authorize' }),
    },
    false,
  )
  expect(location.search).toBe('?keep=1')
  expect(await screen.findByText(/Authorization was cancelled/)).toBeTruthy()
  await user.click(button('Connect Jira'))
  await screen.findByText(/Unexpected authorization address/)
  const services = within(screen.getByRole('group', { name: 'Service' }))
  await user.click(services.getByText('Calendar'))
  expect(screen.getByText(/New Google Calendar connections are unavailable/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Connect Google Calendar' })).toBeNull()
  expect(changes()).toEqual([{ route: 'POST /api/connections/jira/start', body: {} }])
})

it('blocks requests when the connection state is unverifiable and recovers on retry', async () => {
  let ready = false
  const { user, changes } = await workspace(
    { 'GET /api/connections': () => (ready ? linked('r1', []) : Response.json({})) },
    false,
  )
  expect((await screen.findByRole('alert')).textContent).toContain('Could not verify')
  expect(message().disabled).toBe(true)
  ready = true
  await user.click(button('Retry'))
  await screen.findByText('Private meeting notes')
  expect(message().disabled).toBe(false)
  expect(changes()).toHaveLength(0)
})

it.each([true, false])(
  'rejects stale shared connections and never uses their data (owner=%s)',
  async (owner) => {
    const { user, calls, changes } = await workspace(
      {
        'GET /api/connections': () =>
          linked('r1', [{ ...first, id: 'workspace', label: 'Project connection', target: null }]),
      },
      owner,
    )
    await screen.findByRole('alert')
    expect(message().disabled).toBe(true)
    expect(calls.map((call) => call.route)).not.toContain('GET /api/overview')
    await user.click(screen.getByTitle('GitHub connections'))
    expect(screen.queryByText(/project connection|workspace defaults|use account/i)).toBeNull()
    expect(changes()).toHaveLength(0)
  },
)

it('offers a switch only for a personal account with a concrete target', async () => {
  const saved = { ...second, target: { id: 'member-install', label: 'test · Selected repositories' } }
  const { user, changes } = await workspace({
    'GET /api/connections': () => linked('r1', [first, saved]),
    'POST /api/connections/github/b/select': () =>
      linked('r2', [
        { ...first, active: false },
        { ...saved, active: true },
      ]),
  })
  await user.click(screen.getByTitle('GitHub connections'))
  await user.click(row('Personal').getByText('Use account'))
  await waitFor(() => expect(row('Personal').getByText('Active')).toBeTruthy())
  expect(changes()).toEqual([
    { route: 'POST /api/connections/github/b/select', body: { target_id: 'member-install' } },
  ])
})

it('requires a new grant for an expired connection and explains service-specific revocation', async () => {
  const provider = (name: string) => ({
    provider: name,
    configured: true,
    accounts: [{ ...first, reconnect: true, target: null }],
  })
  const { user, changes } = await workspace(
    {
      'GET /api/connections': () =>
        Response.json({
          revision: 'next',
          providers: [provider('calendar'), provider('jira'), provider('github')],
        }),
    },
    false,
  )
  expect(screen.queryByRole('button', { name: 'Suggest My schedule' })).toBeNull()
  await user.click(screen.getByTitle('Jira connections'))
  expect(button('Reconnect')).toBeTruthy()
  expect(screen.queryByText('Choose project')).toBeNull()
  await user.click(button('Disconnect'))
  expect(screen.getByRole('link', { name: 'Atlassian connected apps' }).getAttribute('href')).toBe(
    'https://id.atlassian.com/manage-profile/apps',
  )
  await user.click(within(screen.getByRole('group', { name: 'Service' })).getByText('Calendar'))
  await user.click(button('Disconnect'))
  expect(screen.getByText(/revocation of this app’s Calendar access/)).toBeTruthy()
  expect(changes()).toHaveLength(0)
})

it.each([
  ['expired', /session or connection selection changed/],
  ['provider', /provider could not verify/],
  ['unavailable', /account service is temporarily unavailable/],
] as const)('shows a fixed, safe failure reason for %s callbacks', async (reason, message) => {
  history.replaceState(null, '', '/?connection=jira&result=' + reason)
  await workspace({ 'GET /api/connections': () => linked() }, false)
  expect(await screen.findByText(message)).toBeTruthy()
  expect(location.search).toBe('')
})

it.each([
  { owner: 'team', repo: 'core', body: 'Update' },
  { owner: 'team', repo: '../other', pull_number: 1, body: 'Update' },
  { owner: 'team', repo: 'core', pull_number: 0, body: 'Update' },
])('requires an unambiguous GitHub destination before sending a comment', async (body) => {
  const { user, changes } = await workspace(
    {
      'GET /api/connections': () => linked(),
      'POST /api/chats/8/ask': () =>
        stream({
          type: 'confirm',
          token: 'sample',
          endpoint: '/github/pulls/comments:create',
          destination: 'Work · team · All repositories',
          body,
        }),
      'POST /api/chats/8/confirm': () =>
        stream({ type: 'done', message: { role: 'assistant', content: 'Cancelled' } }),
    },
    false,
  )
  await user.click(button('Sprint planning'))
  await screen.findByText('Send a message to get started.')
  await user.type(message(), 'Comment on the PR{Enter}')
  expect((await screen.findByRole('alert')).textContent).toContain('Cannot verify')
  const approve = button('Confirm and send')
  expect(approve.hasAttribute('disabled')).toBe(true)
  await user.click(approve)
  expect(changes()).toHaveLength(1)
  await user.click(button('Cancel'))
  await screen.findByText('Cancelled')
  expect(changes().at(-1)).toEqual({
    route: 'POST /api/chats/8/confirm',
    body: { token: 'sample', approve: false },
  })
})

it('offers a cross-provider briefing without submitting until the user sends', async () => {
  const { user, changes } = await workspace()
  await user.click(button('Suggest meeting brief'))
  expect(message().value).toBe('Prepare a meeting brief')
  expect(changes()).toEqual([])
})

it('offers fixed GitHub filters only for a trusted clarification', async () => {
  const { user, changes } = await workspace({
    'GET /api/chats/8/messages': () =>
      Response.json([
        { role: 'user', content: 'What is open on GitHub?' },
        { role: 'assistant', content: 'Choose a view', meta: { clarify: 'github_pulls' } },
      ]),
    'POST /api/chats/8/ask': () =>
      stream({ type: 'done', message: { role: 'assistant', content: 'No requests' } }),
  })
  await user.click(button('Sprint planning'))
  await user.click(await screen.findByRole('button', { name: 'My review queue' }))
  await screen.findByText('No requests')
  expect(changes()).toHaveLength(1)
  expect(changes()[0].body).toMatchObject({ prompt: 'Which PRs need my review?' })
  expect(screen.queryByRole('group', { name: 'Choose a pull request view' })).toBeNull()
})
