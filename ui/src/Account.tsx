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
import {
  ArrowRight,
  ChevronDown,
  Eye,
  EyeOff,
  KeyRound,
  LoaderCircle,
  LogOut,
  UserRoundPlus,
} from 'lucide-react'
import type { Overview } from './api'
import { Landscape } from './Landscape'
import { Brand, providers, sources } from './Overview'
import './Account.css'

export type User = {
  id: string
  email: string
  name: string
  is_owner: boolean
  has_password: boolean
}
type Session = { user: User | null; google_client_id: string | null }
type SignOut = () => Promise<void>
const PasswordChanged = createContext<() => void>(() => {})
const expired = 'Your session expired. Sign in again to continue.'

async function auth(path: string, data?: Record<string, string>, signal?: AbortSignal) {
  const response = await fetch('/api/auth/' + path, {
    method: data ? 'POST' : 'GET',
    mode: 'same-origin',
    credentials: 'same-origin',
    cache: 'no-store',
    redirect: 'error',
    headers: data ? { 'Content-Type': 'application/json' } : {},
    body: data ? JSON.stringify(data) : undefined,
    signal,
  }).catch(() => {
    throw new Error('Could not reach the workspace. Check your connection.')
  })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    if (response.status === 401 && ['accounts', 'logout', 'password'].includes(path)) {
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
      setSession((old) => ({ user: null, google_client_id: old?.google_client_id ?? null }))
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

  const login = useCallback(async (data: Record<string, string>) => {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      await auth('credential' in data ? 'google' : 'login', data)
      const value = await currentSession()
      if (!value.user)
        throw new Error('Sign-in did not start a session. Check your cookie settings and retry.')
      setSession(value)
      notifySessionChange()
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      pending.current = false
      setBusy(false)
    }
  }, [])
  const googleLogin = useCallback((credential: string) => void login({ credential }), [login])

  async function signOut() {
    await auth('logout', {})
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
            <img width="35" height="35" src="/mark.svg" alt="" />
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
              <h1>Sign in</h1>
              <p>Use your IT Assistant account to continue.</p>
              <form
                className="account-form"
                method="post"
                onSubmit={(event) => {
                  event.preventDefault()
                  const fields = new FormData(event.currentTarget)
                  void login({
                    email: String(fields.get('email')).trim(),
                    password: String(fields.get('password')),
                  })
                }}
              >
                <label>
                  Email address
                  <input type="email" name="email" autoComplete="username" required maxLength={254} />
                </label>
                <PasswordField label="Password" name="password" />
                {error && <div role="alert">{error}</div>}
                <button type="submit" className="primary" disabled={busy}>
                  {busy ? (
                    <>
                      Signing in… <LoaderCircle size={18} className="spin" />
                    </>
                  ) : (
                    <>
                      Sign in <ArrowRight size={18} />
                    </>
                  )}
                </button>
              </form>
              {session.google_client_id ? (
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

type Action = 'accounts' | 'password'
export function AccountSettings({
  user,
  signOut,
  overview,
}: {
  user: User
  signOut: SignOut
  overview: Overview
}) {
  const [section, setSection] = useState<Action | null>(null)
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
    if (!section || (section === 'accounts' && !user.is_owner)) return
    const fields = new FormData(event.currentTarget)
    const password = String(fields.get('new_password'))
    void perform(async () => {
      if (Array.from(password).length < 12 || !password.trim()) throw new Error('Use at least 12 characters.')
      if (section === 'password') {
        if (password !== fields.get('confirmation')) throw new Error('The passwords do not match.')
        await auth('password', {
          current_password: String(fields.get('current_password') ?? ''),
          new_password: password,
        })
        markPassword()
        setNotice({ error: false, message: 'Password saved. All other sessions have been signed out.' })
      } else {
        const name = String(fields.get('name')).trim()
        if (!name) throw new Error('Enter a name for the account.')
        await auth('accounts', { name, email: String(fields.get('email')).trim(), password })
        setNotice({
          error: false,
          message: 'Account created. Share the password privately with the new member.',
        })
      }
      setSection(null)
    })
  }

  function toggle(action: Action, label: string, icon: ReactNode) {
    return (
      <button
        type="button"
        className="account-toggle"
        disabled={pending}
        aria-expanded={section === action}
        onClick={() => {
          setNotice(null)
          setSection(section === action ? null : action)
        }}
      >
        {icon}
        {label}
        <ChevronDown size={16} />
      </button>
    )
  }

  return (
    <div className="account-settings">
      <div className="account-profile">
        <strong>{user.name}</strong>
        <span>{user.is_owner ? 'Owner' : 'Member'}</span>
        <small>{user.email}</small>
      </div>
      {toggle('password', user.has_password ? 'Change password' : 'Set a password', <KeyRound size={17} />)}
      {section === 'password' && (
        <form className="account-form" method="post" onSubmit={submit}>
          {user.has_password && <PasswordField label="Current password" name="current_password" />}
          <PasswordField label="New password" name="new_password" create />
          <PasswordField label="Confirm new password" name="confirmation" create />
          <button type="submit" disabled={pending} className="primary">
            Save password
          </button>
        </form>
      )}
      {user.is_owner && toggle('accounts', 'Add account', <UserRoundPlus size={17} />)}
      {user.is_owner && section === 'accounts' && (
        <form className="account-form" method="post" onSubmit={submit}>
          <label>
            Name
            <input name="name" required maxLength={100} autoComplete="off" />
          </label>
          <label>
            Email address
            <input name="email" type="email" required maxLength={254} autoComplete="off" />
          </label>
          <PasswordField label="Initial password" name="new_password" create />
          <button type="submit" disabled={pending} className="primary">
            Create account
          </button>
        </form>
      )}
      {notice && <div role={notice.error ? 'alert' : 'status'}>{notice.message}</div>}
      <div className="account-connections">
        <strong>Connections</strong>
        {user.is_owner &&
          sources.map((key) => (
            <div key={key}>
              <Brand name={key} />
              {providers[key]}
              <span>{overview[key] ? 'Connected' : 'Unavailable'}</span>
            </div>
          ))}
        <p>{user.is_owner && 'Status reflects the latest overview. '}Personal connections are unavailable.</p>
      </div>
      <button type="button" className="soft" disabled={pending} onClick={() => void perform(signOut)}>
        <LogOut size={16} />
        Sign out
      </button>
    </div>
  )
}
