import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react'
import { ArrowRight, ChevronDown, Eye, EyeOff, KeyRound, LoaderCircle, LogOut } from 'lucide-react'
import { scopedHeaders } from './api'
import { Landscape } from './Landscape'
import './Account.css'

export type User = {
  id: string
  email: string
  name: string
  is_owner: boolean
  has_password: boolean
}
type Session = { user: User | null; google_client_id: string | null; registration_enabled?: boolean }
type SignOut = () => Promise<void>
const PasswordChanged = createContext<() => void>(() => {})
const expired = 'Your session expired. Sign in again to continue.'

async function auth(path: string, data?: Record<string, string>, signal?: AbortSignal, userId?: string) {
  const response = await fetch('/api/auth/' + path, {
    method: data ? 'POST' : 'GET',
    mode: 'same-origin',
    credentials: 'same-origin',
    cache: 'no-store',
    redirect: 'error',
    headers: {
      ...scopedHeaders(userId ? { userId } : undefined),
      ...(data ? { 'Content-Type': 'application/json' } : {}),
    },
    body: data ? JSON.stringify(data) : undefined,
    signal,
  }).catch(() => {
    throw new Error('Could not reach the workspace. Check your connection.')
  })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    if (response.status === 401 && ['logout', 'password'].includes(path)) {
      window.dispatchEvent(new Event('workspace:unauthorized'))
    }
    throw new Error(typeof error?.detail === 'string' ? error.detail : 'Request failed. Please try again.')
  }
  return response
}

async function currentSession(signal?: AbortSignal): Promise<Session> {
  const value = await (await auth('me', undefined, signal)).json().catch(() => null)
  const user = value?.user
  if (
    !value ||
    (value.google_client_id !== null && typeof value.google_client_id !== 'string') ||
    (user !== null &&
      (!user ||
        typeof user.id !== 'string' ||
        !user.id ||
        typeof user.email !== 'string' ||
        typeof user.name !== 'string' ||
        typeof user.is_owner !== 'boolean' ||
        typeof user.has_password !== 'boolean'))
  )
    throw new Error('Could not verify this session. Please retry.')
  return value
}

type GoogleIdentity = {
  initialize(options: { client_id: string; callback: (result: { credential: string }) => void }): void
  renderButton(element: HTMLElement, options: { theme: string; size: string; width: string }): void
  disableAutoSelect(): void
}
function googleIdentity() {
  return (window as Window & { google?: { accounts?: { id?: GoogleIdentity } } }).google?.accounts?.id
}

function GoogleButton({ clientId, submit }: { clientId: string; submit: (credential: string) => void }) {
  const target = useRef<HTMLDivElement>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading')
  useEffect(() => {
    const root = target.current!
    let active = true
    function fail() {
      if (active) setStatus('failed')
    }
    const timer = window.setTimeout(fail, 12000)
    function render() {
      window.clearTimeout(timer)
      const google = googleIdentity()
      if (!google) return fail()
      try {
        google.initialize({
          client_id: clientId,
          callback: ({ credential }) => {
            if (active && credential) submit(credential)
          },
        })
        google.renderButton(root, {
          theme: 'outline',
          size: 'large',
          width: String(Math.min(400, root.clientWidth || 320)),
        })
        setStatus('ready')
      } catch {
        fail()
      }
    }
    let script = document.querySelector<HTMLScriptElement>(
      'script[src="https://accounts.google.com/gsi/client"]',
    )
    if (googleIdentity()) render()
    else {
      const insert = !script
      if (!script) {
        script = document.createElement('script')
        script.src = 'https://accounts.google.com/gsi/client'
        script.referrerPolicy = 'strict-origin-when-cross-origin'
        script.async = true
      }
      script.addEventListener('load', render)
      script.addEventListener('error', fail)
      if (insert) document.head.appendChild(script)
    }
    return () => {
      active = false
      window.clearTimeout(timer)
      script?.removeEventListener('load', render)
      script?.removeEventListener('error', fail)
      root.replaceChildren()
    }
  }, [clientId, submit])
  return (
    <div className="account-google">
      {status === 'ready' && <span>or</span>}
      {status === 'failed' && <p>Google sign-in is unavailable. Try email and password.</p>}
      {status === 'loading' && <p role="status">Loading Google sign-in…</p>}
      <div ref={target} />
    </div>
  )
}

function PasswordField({ label, name, create = false }: { label: string; name: string; create?: boolean }) {
  const [visible, setVisible] = useState(false)
  return (
    <div>
      <label htmlFor={'account-' + name}>{label}</label>
      <div className="account-password">
        <input
          id={'account-' + name}
          name={name}
          type={visible ? 'text' : 'password'}
          required
          autoComplete={create ? 'new-password' : 'current-password'}
          minLength={create ? 12 : 1}
          maxLength={256}
          placeholder={create ? 'At least 12 characters' : undefined}
        />
        <button
          type="button"
          className="icon"
          aria-label={(visible ? 'Hide ' : 'Show ') + label.toLowerCase()}
          onClick={() => setVisible(!visible)}
        >
          {visible ? <EyeOff size={17} /> : <Eye size={17} />}
        </button>
      </div>
    </div>
  )
}

// No identity or credential is stored in this cross-tab notification.
function notifySessionChange() {
  try {
    localStorage.setItem('workspace-session-change', Date.now().toString())
    localStorage.removeItem('workspace-session-change')
  } catch {
    // Browsers without web storage still revalidate on focus.
  }
}

export function LoginGate({ children }: { children: (user: User, signOut: SignOut) => ReactNode }) {
  const [session, setSession] = useState<Session | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [busy, setBusy] = useState(false)
  const [create, setCreate] = useState(false)
  const canRegister = session?.registration_enabled === true
  const registering = canRegister && create
  const pending = useRef(false)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    currentSession(signal).then(
      (value) => {
        if (!signal.aborted) setSession(value)
      },
      (reason) => {
        if (!signal.aborted) setError(reason.message)
      },
    )
    function unauthorized() {
      controller.abort()
      setSession((old) => ({
        user: null,
        google_client_id: old?.google_client_id ?? null,
        registration_enabled: old?.registration_enabled === true,
      }))
      setError(expired)
    }
    function changed(e: StorageEvent) {
      if (e.key === 'workspace-session-change' && e.newValue) {
        controller.abort()
        setSession(null)
        setError('')
        setRetry((v) => v + 1)
      }
    }
    window.addEventListener('storage', changed)
    window.addEventListener('workspace:unauthorized', unauthorized)
    return () => {
      controller.abort()
      window.removeEventListener('storage', changed)
      window.removeEventListener('workspace:unauthorized', unauthorized)
    }
  }, [retry])

  useEffect(() => {
    if (!session?.user) return
    const id = session.user.id
    const abort = new AbortController()
    async function check() {
      if (document.hidden || abort.signal.aborted) return
      try {
        const updated = await currentSession(abort.signal)
        if (!abort.signal.aborted && updated.user?.id !== id) {
          setSession(updated)
          setError(updated.user ? '' : expired)
        }
      } catch {
        // Network errors are surfaced by protected requests.
      }
    }
    const timer = window.setInterval(check, 60000)
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check)
      abort.abort()
    }
  }, [session?.user?.id])

  const login = useCallback(async (path: 'login' | 'register' | 'google', data: Record<string, string>) => {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      await auth(path, data)
      const value = await currentSession()
      if (!value.user)
        throw new Error('Sign-in did not start a session. Check your cookie settings and retry.')
      setCreate(false)
      setSession(value)
      notifySessionChange()
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      pending.current = false
      setBusy(false)
    }
  }, [])
  const googleLogin = useCallback((credential: string) => void login('google', { credential }), [login])

  async function signOut() {
    await auth('logout', {}, undefined, session?.user?.id)
    notifySessionChange()
    setSession(null)
    setError('')
    setRetry((previous) => previous + 1)
    googleIdentity()?.disableAutoSelect()
  }

  if (session?.user) {
    const update = () =>
      setSession((previous) =>
        previous?.user ? { ...previous, user: { ...previous.user, has_password: true } } : previous,
      )
    return (
      <PasswordChanged.Provider value={update} key={session.user.id}>
        {children(session.user, signOut)}
      </PasswordChanged.Provider>
    )
  }
  return (
    <main className="account-page">
      <section className="account-card">
        <div className="account-poster">
          <div className="wordmark">
            <img width="35" height="35" src="/mark.svg?v=2" alt="" />
            IT Assistant
          </div>
          <p>
            Your meetings,
            <br />
            <span>in one place.</span>
          </p>
          <Landscape />
        </div>
        <div className="account-access">
          {session ? (
            <>
              <h1>{registering ? 'Create account' : 'Sign in'}</h1>
              <p>
                {registering
                  ? 'Enter your name, email and a new password.'
                  : 'Use your IT Assistant account to continue.'}
              </p>
              <form
                key={registering ? 'register' : 'login'}
                className="account-form"
                method="post"
                onSubmit={(event) => {
                  event.preventDefault()
                  const fields = new FormData(event.currentTarget)
                  const email = String(fields.get('email')).trim()
                  const password = String(fields.get('password'))
                  if (!registering) return void login('login', { email, password })
                  const name = String(fields.get('name')).trim()
                  if (!name) return setError('Enter your name.')
                  if (!password.trim() || Array.from(password).length < 12)
                    return setError('Use at least 12 characters.')
                  void login('register', { name, email, password })
                }}
              >
                {registering && (
                  <label>
                    Name
                    <input name="name" required maxLength={100} autoComplete="name" />
                  </label>
                )}
                <label>
                  Email address
                  <input type="email" name="email" autoComplete="username" required maxLength={254} />
                </label>
                <PasswordField label="Password" name="password" create={registering} />
                {error && <div role="alert">{error}</div>}
                <button type="submit" className="primary" disabled={busy}>
                  {busy ? (
                    <>
                      {registering ? 'Creating account…' : 'Signing in…'}{' '}
                      <LoaderCircle size={18} className="spin" />
                    </>
                  ) : (
                    <>
                      {registering ? 'Create account' : 'Sign in'} <ArrowRight size={18} />
                    </>
                  )}
                </button>
                {canRegister && (
                  <button
                    type="button"
                    className="soft"
                    disabled={busy}
                    onClick={() => {
                      setCreate(!registering)
                      setError('')
                    }}
                  >
                    {registering ? 'Back to sign in' : 'Add account'}
                  </button>
                )}
              </form>
              {registering ? null : session.google_client_id ? (
                <GoogleButton clientId={session.google_client_id} submit={googleLogin} />
              ) : (
                <p className="account-google-off">Google sign-in is unavailable.</p>
              )}
            </>
          ) : error ? (
            <>
              <h1>Connection issue</h1>
              <p role="alert">{error}</p>
              <button
                className="primary"
                onClick={() => {
                  setError('')
                  setRetry(retry + 1)
                }}
              >
                Try again
              </button>
            </>
          ) : (
            <p role="status">
              <LoaderCircle size={18} className="spin" /> Checking your session…
            </p>
          )}
        </div>
      </section>
    </main>
  )
}

export function AccountSettings({ user, signOut }: { user: User; signOut: SignOut }) {
  const [editing, setEditing] = useState(false)
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState<{ error: boolean; message: string } | null>(null)
  const markPassword = useContext(PasswordChanged)

  async function perform(task: () => Promise<void>) {
    if (pending) return
    setNotice(null)
    setPending(true)
    try {
      await task()
    } catch (reason) {
      setNotice({ error: true, message: (reason as Error).message })
    } finally {
      setPending(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const password = String(fields.get('new_password'))
    void perform(async () => {
      if (Array.from(password).length < 12 || !password.trim()) throw new Error('Use at least 12 characters.')
      if (password !== fields.get('confirmation')) throw new Error('The passwords do not match.')
      await auth(
        'password',
        {
          current_password: String(fields.get('current_password') ?? ''),
          new_password: password,
        },
        undefined,
        user.id,
      )
      markPassword()
      setNotice({ error: false, message: 'Password saved. All other sessions have been signed out.' })
      setEditing(false)
    })
  }

  return (
    <div className="account-settings">
      <div className="account-profile">
        <strong>{user.name}</strong>
        <span>{user.is_owner ? 'Owner' : 'Member'}</span>
        <small>{user.email}</small>
      </div>
      <button
        type="button"
        className="account-toggle"
        disabled={pending}
        aria-expanded={editing}
        onClick={() => {
          setNotice(null)
          setEditing(!editing)
        }}
      >
        <KeyRound size={17} />
        {user.has_password ? 'Change password' : 'Set a password'}
        <ChevronDown size={16} />
      </button>
      {editing && (
        <form className="account-form" method="post" onSubmit={submit}>
          {user.has_password && <PasswordField label="Current password" name="current_password" />}
          <PasswordField label="New password" name="new_password" create />
          <PasswordField label="Confirm new password" name="confirmation" create />
          <button type="submit" disabled={pending} className="primary">
            Save password
          </button>
        </form>
      )}
      {notice && <div role={notice.error ? 'alert' : 'status'}>{notice.message}</div>}
      <button type="button" className="soft" disabled={pending} onClick={() => void perform(signOut)}>
        <LogOut size={16} />
        Sign out
      </button>
    </div>
  )
}
