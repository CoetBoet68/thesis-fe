import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { AccountSettings, LoginGate, type User } from './Account'

const owner: User = {
  id: 'one',
  email: 'owner@example.test',
  name: 'Owner One',
  is_owner: true,
  has_password: true,
}
const member = { ...owner, name: 'Member Two', id: 'two', is_owner: false, email: 'member@example.test' }
const password = 'example for test only'
const session = (user: User | null, google_client_id: string | null = null) =>
  Response.json({ user, google_client_id })
const failure = (status: number, detail: string) => Response.json({ detail }, { status })
const gate = <LoginGate>{(user, signOut) => <AccountSettings user={user} signOut={signOut} />}</LoginGate>

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  document
    .querySelectorAll('script[src="https://accounts.google.com/gsi/client"]')
    .forEach((node) => node.remove())
})

function mockRequests(...responses: Response[]) {
  const mock = vi.fn<typeof fetch>()
  for (const response of responses) mock.mockResolvedValueOnce(response)
  vi.stubGlobal('fetch', mock)
  return mock
}
function button(name: string) {
  return screen.getByRole('button', { name })
}
function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

it('keeps content private through rejected sign-in, verifies the cookie and signs out', async () => {
  const requests = mockRequests(
    session(null),
    failure(401, 'Incorrect email or password.'),
    session(owner),
    session(owner),
    session(null),
    session(null),
  )
  const ui = userEvent.setup()
  render(gate)
  await screen.findByText('Google sign-in is unavailable.')
  expect(document.querySelector('script[src*="accounts.google.com"]')).toBeNull()
  expect(screen.queryByText(owner.name)).toBeNull()
  expect(screen.queryByText(/sign up/i)).toBeNull()

  fill('Email address', owner.email)
  fill('Password', password)
  await ui.click(button('Sign in'))
  expect((await screen.findByRole('alert')).textContent).toBe('Incorrect email or password.')
  expect(requests).toHaveBeenNthCalledWith(
    2,
    '/api/auth/login',
    expect.objectContaining({
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      body: JSON.stringify({ email: owner.email, password }),
    }),
  )
  await ui.click(button('Sign in'))
  await screen.findByText(owner.name)
  await ui.click(button('Sign out'))
  await screen.findByLabelText('Password')
  expect(requests.mock.calls.map(([url]) => url)).toEqual([
    '/api/auth/me',
    '/api/auth/login',
    '/api/auth/login',
    '/api/auth/me',
    '/api/auth/logout',
    '/api/auth/me',
  ])
  expect(screen.queryByText(owner.name)).toBeNull()
  expect(new Headers(requests.mock.calls[4][1]?.headers).get('X-Workspace-User')).toBe(owner.id)
  expect(new Headers(requests.mock.calls[0][1]?.headers).has('X-Workspace-User')).toBe(false)
  expect(localStorage.length).toBe(0)
  expect(sessionStorage.length).toBe(0)
})

it('requires a valid session even after a successful login response', async () => {
  mockRequests(session(null), session(owner), session(null))
  render(gate)
  await screen.findByLabelText('Password')
  fill('Email address', owner.email)
  fill('Password', password)
  fireEvent.click(button('Sign in'))
  expect((await screen.findByRole('alert')).textContent).toMatch(/cookie settings/)
  expect(screen.queryByText(owner.name)).toBeNull()
})

it('fails closed on malformed session data and supports retry', async () => {
  mockRequests(
    Response.json({ user: { ...member, is_owner: 'true' }, google_client_id: null }),
    session(member),
  )
  render(gate)
  await screen.findByRole('alert')
  expect(screen.queryByText(member.name)).toBeNull()
  fireEvent.click(button('Try again'))
  await screen.findByText(member.name)
})

it('removes protected content on expiry and never presents owner controls or services to members', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => session(member)),
  )
  render(<StrictMode>{gate}</StrictMode>)
  await screen.findByText(member.name)
  expect(screen.queryByText('Add account')).toBeNull()
  expect(screen.queryByText(/Jira|GitHub|Google Calendar|Connected/)).toBeNull()
  act(() => {
    window.dispatchEvent(new Event('workspace:unauthorized'))
  })
  expect(screen.queryByText(member.email)).toBeNull()
  expect(screen.getByRole('alert').textContent).toContain('session expired')
})

it('delegates the configured Google button to GIS and sends the credential only to the same-origin bridge', async () => {
  const requests = mockRequests(session(null, 'test-client'), session(member), session(member))
  const initialize = vi.fn()
  const renderButton = vi.fn()
  vi.stubGlobal('google', { accounts: { id: { initialize, renderButton, disableAutoSelect: vi.fn() } } })
  render(gate)
  await waitFor(() => expect(renderButton).toHaveBeenCalledOnce())
  const options = initialize.mock.calls[0][0]
  expect(options.client_id).toBe('test-client')
  act(() => {
    options.callback({ credential: 'fixture' })
  })
  await screen.findByText(member.email)
  expect(requests).toHaveBeenNthCalledWith(
    2,
    '/api/auth/google',
    expect.objectContaining({
      method: 'POST',
      mode: 'same-origin',
      body: JSON.stringify({ credential: 'fixture' }),
    }),
  )
})

it('keeps password sign-in available if the official Google script fails', async () => {
  mockRequests(session(null, 'test-client'))
  render(gate)
  await screen.findByText('Loading Google sign-in…')
  const script = document.querySelector('script[src="https://accounts.google.com/gsi/client"]')!
  fireEvent.error(script)
  expect(screen.getByText(/Google sign-in is unavailable/)).toBeTruthy()
  expect(button('Sign in').hasAttribute('disabled')).toBe(false)
})

it.each([undefined, false, 'true', 1])(
  'hides registration unless explicitly enabled, flag=%s',
  async (flag) => {
    const mock = mockRequests(
      Response.json({ user: null, google_client_id: null, registration_enabled: flag }),
    )
    render(gate)
    await screen.findByLabelText('Password')
    expect(button('Sign in')).toBeTruthy()
    expect(screen.queryByText(/add account|create account|register|sign up/i)).toBeNull()
    expect(screen.queryByLabelText('Name')).toBeNull()
    expect(mock).toHaveBeenCalledTimes(1)
  },
)

it.each([owner, member])('never shows account creation in signed-in settings for $name', async (user) => {
  mockRequests(Response.json({ user, google_client_id: null, registration_enabled: true }))
  render(gate)
  await screen.findByText(user.email)
  expect(screen.queryByText(/add account|create account|register|sign up/i)).toBeNull()
  expect(button('Change password')).toBeTruthy()
})

it('allows opt-in registration at sign-in and verifies the new session', async () => {
  const requests = mockRequests(
    Response.json({ user: null, google_client_id: null, registration_enabled: true }),
    failure(409, 'That email is already in use.'),
    session(member),
    session(member),
  )
  render(gate)
  await screen.findByLabelText('Password')
  fireEvent.click(button('Add account'))
  fill('Name', member.name)
  fill('Email address', member.email)
  fill('Password', password)
  fireEvent.click(button('Create account'))
  expect((await screen.findByRole('alert')).textContent).toMatch(/already in use/)
  fireEvent.click(button('Create account'))
  await screen.findByText(member.email)
  expect(requests).toHaveBeenNthCalledWith(
    3,
    '/api/auth/register',
    expect.objectContaining({
      method: 'POST',
      mode: 'same-origin',
      body: JSON.stringify({ name: member.name, email: member.email, password }),
    }),
  )
  expect(requests.mock.calls[3][0]).toBe('/api/auth/me')
  expect(screen.queryByText('Add account')).toBeNull()
})

it('leaves normal login available with registration enabled and clears the abandoned password', async () => {
  const requests = mockRequests(
    Response.json({ user: null, google_client_id: null, registration_enabled: true }),
    session(owner),
    session(owner),
  )
  render(gate)
  await screen.findByLabelText('Password')
  fireEvent.click(button('Add account'))
  fill('Password', password)
  fireEvent.click(button('Back to sign in'))
  expect(screen.getByLabelText<HTMLInputElement>('Password').value).toBe('')
  fill('Email address', owner.email)
  fill('Password', password)
  fireEvent.click(button('Sign in'))
  await screen.findByText(owner.name)
  expect(requests.mock.calls.map(([url]) => url)).toEqual(['/api/auth/me', '/api/auth/login', '/api/auth/me'])
})

it.each([true, false])(
  'validates password confirmation and supports existing password = %s',
  async (has_password) => {
    const mock = mockRequests(session({ ...member, has_password }), session(member))
    render(gate)
    await screen.findByText(member.email)
    fireEvent.click(button(has_password ? 'Change password' : 'Set a password'))
    if (has_password) fill('Current password', 'fixture')
    else expect(screen.queryByLabelText('Current password')).toBeNull()
    fill('New password', password)
    fill('Confirm new password', password + 'x')
    fireEvent.click(button('Save password'))
    expect((await screen.findByRole('alert')).textContent).toMatch(/do not match/)
    expect(mock).toHaveBeenCalledTimes(1)
    fill('Confirm new password', password)
    fireEvent.click(button('Save password'))
    await screen.findByRole('status')
    expect(mock).toHaveBeenLastCalledWith(
      '/api/auth/password',
      expect.objectContaining({
        body: JSON.stringify({ current_password: has_password ? 'fixture' : '', new_password: password }),
        headers: expect.objectContaining({ 'X-Workspace-User': member.id }),
      }),
    )
    expect(screen.queryByLabelText('New password')).toBeNull()
    expect(button('Change password')).toBeTruthy()
  },
)

it('keeps the user informed if sign-out cannot be confirmed', async () => {
  mockRequests(session(member), failure(503, 'Sign out failed.'))
  render(gate)
  await screen.findByText(member.email)
  fireEvent.click(button('Sign out'))
  expect((await screen.findByRole('alert')).textContent).toContain('Sign out failed.')
  expect(screen.getByText(member.email)).toBeTruthy()
})
