import { useCallback, useEffect, useRef, useState } from 'react'
import { request } from './api'
import { providers, sources, type Source } from './Overview'
import type { User } from './Account'

export type Target = { id: string; label: string }
export type LinkedAccount = Target & { active: boolean; target: Target | null; reconnect: boolean }
export type Provider = {
  provider: Source
  configured: boolean
  install_url?: string | null
  accounts: LinkedAccount[]
}
type Snapshot = { revision: string; providers: Provider[] }
const changedKey = 'workspace-connections-change'
const invalid = 'Could not verify the connection details. Please refresh.'

function target(value: unknown): value is Target {
  if (!value || typeof value !== 'object') return false
  const { id, label } = value as Target
  return typeof id === 'string' && !!id.trim() && typeof label === 'string' && !!label.trim()
}

export function parseConnections(value: unknown, owner: boolean): Snapshot {
  const snapshot = value as Snapshot
  if (
    typeof snapshot?.revision !== 'string' ||
    !/^[!-~]{1,256}$/.test(snapshot.revision) ||
    !Array.isArray(snapshot.providers) ||
    snapshot.providers.length !== sources.length
  )
    throw new Error(invalid)
  for (const source of sources) {
    const entry = snapshot.providers.find((item) => item?.provider === source)
    if (
      !entry ||
      typeof entry.configured !== 'boolean' ||
      !Array.isArray(entry.accounts) ||
      entry.accounts.some(
        (item) =>
          !target(item) ||
          !/^[A-Za-z0-9_-]+$/.test(item.id) ||
          typeof item.active !== 'boolean' ||
          typeof item.reconnect !== 'boolean' ||
          (item.target !== null && !target(item.target)) ||
          (item.id === 'workspace' && (!owner || item.target !== null)),
      ) ||
      entry.accounts.filter((account) => account.active).length > 1 ||
      new Set(entry.accounts.map((account) => account.id)).size !== entry.accounts.length
    )
      throw new Error(invalid)
  }
  return snapshot
}

export function selectedAccount(provider?: Provider) {
  return provider?.accounts.find(
    (a) => a.active && !a.reconnect && ((provider.configured && a.target) || a.id === 'workspace'),
  )
}

export function githubInstallation(provider?: Provider) {
  const url = provider?.install_url
  if (provider?.provider !== 'github' || !provider.configured || typeof url !== 'string') return
  if (/^https:\/\/github\.com\/apps\/[a-zA-Z0-9-]+\/installations\/new$/.test(url)) return url
}

const destinations = {
  github: 'https://github.com/login/oauth/authorize',
  jira: 'https://auth.atlassian.com/authorize',
  calendar: 'https://accounts.google.com/o/oauth2/v2/auth',
}
export function providerLoginUrl(source: Source, value: unknown) {
  if (typeof value === 'string' && URL.canParse(value)) {
    const url = new URL(value)
    if (url.origin + url.pathname === destinations[source] && !url.username && !url.password && !url.hash)
      return url.href
  }
  throw new Error('Unexpected authorization address. Please retry.')
}

function notifyTabs() {
  // No identity, target, authorization code or token belongs in web storage.
  try {
    localStorage.setItem(changedKey, String(Date.now()))
    localStorage.removeItem(changedKey)
  } catch {
    // Tabs also revalidate on focus and the server checks every revision.
  }
}

const callbackErrors = {
  error: 'Authorization was cancelled or failed. Try connecting again.',
  expired: 'Your session or connection selection changed. Start again from this tab.',
  provider: 'The provider could not verify the connection. Check the permissions and try again.',
  unavailable: 'The account service is temporarily unavailable. Try again later.',
} as const

function callback() {
  const params = new URLSearchParams(location.search)
  const source = params.get('connection') as Source
  const result = params.get('result')
  if (!sources.includes(source) || !result) return null
  if (result === 'success') return { source, result, error: null }
  if (!Object.hasOwn(callbackErrors, result)) return null
  return { source, result, error: callbackErrors[result as keyof typeof callbackErrors] }
}

type Notice = { error: boolean; message: string }
export function useConnections(user: User) {
  const [returned] = useState(callback)
  const [data, setData] = useState<Snapshot | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(
    () =>
      returned && {
        error: !!returned.error,
        message: returned.error ?? providers[returned.source] + ' account linked. Check the selection below.',
      },
  )
  const read = useRef<AbortController | null>(null)
  const write = useRef<AbortController | null>(null)
  const userId = user.id
  const owner = user.is_owner

  const load = useCallback(async () => {
    if (write.current) return
    read.current?.abort()
    const controller = (read.current = new AbortController())
    const { signal } = controller
    setLoading(true)
    try {
      const response = await request('/connections', 'GET', undefined, signal, { userId })
      const snapshot = parseConnections(await response.json().catch(() => null), owner)
      if (!signal.aborted) {
        setData(snapshot)
        setError('')
      }
    } catch (reason) {
      if (!signal.aborted) {
        setData(null)
        setError((reason as Error).message)
      }
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }, [userId, owner])

  useEffect(() => {
    if (!returned) return
    const url = new URL(location.href)
    if (!url.searchParams.has('connection')) return
    url.searchParams.delete('connection')
    url.searchParams.delete('result')
    history.replaceState(history.state, '', url.pathname + url.search + url.hash)
    if (returned.result === 'success') notifyTabs()
  }, [returned])

  useEffect(() => {
    let active = true
    queueMicrotask(() => {
      if (active) void load()
    })
    function invalidate() {
      write.current?.abort()
      write.current = null
      setPending(false)
      setData(null)
      setNotice({ error: true, message: 'Connections changed. Review the current selection and try again.' })
      void load()
    }
    function storage(event: StorageEvent) {
      if (event.key === changedKey && event.newValue) invalidate()
    }
    function focus() {
      if (!document.hidden) void load()
    }
    window.addEventListener('storage', storage)
    window.addEventListener('workspace:connections-conflict', invalidate)
    window.addEventListener('focus', focus)
    document.addEventListener('visibilitychange', focus)
    return () => {
      active = false
      read.current?.abort()
      write.current?.abort()
      window.removeEventListener('storage', storage)
      window.removeEventListener('workspace:connections-conflict', invalidate)
      window.removeEventListener('focus', focus)
      document.removeEventListener('visibilitychange', focus)
    }
  }, [load])

  async function run(
    source: Source,
    action: 'start' | 'select' | 'targets' | 'unlink',
    account?: LinkedAccount,
    targetId?: string,
  ): Promise<Target[] | undefined> {
    if (!data || write.current) return
    const provider = data.providers.find((row) => row.provider === source)!
    if (action === 'start' ? !provider.configured : !account || !provider.accounts.includes(account)) return
    if (!provider.configured && account?.id !== 'workspace' && action !== 'unlink') return
    if (account?.id === 'workspace' && action !== 'select') return
    if (action === 'select' && account?.id !== 'workspace' && !targetId) return
    const controller = (write.current = new AbortController())
    const { signal } = controller
    read.current?.abort()
    setLoading(false)
    setPending(true)
    setNotice(null)
    let selectionSaved = false
    const base = '/connections/' + source + '/' + (account ? encodeURIComponent(account.id) : 'start')
    const path = action === 'select' || action === 'targets' ? base + '/' + action : base
    const body = action === 'unlink' ? undefined : action === 'select' ? { target_id: targetId ?? null } : {}
    try {
      const response = await request(path, action === 'unlink' ? 'DELETE' : 'POST', body, signal, {
        userId,
        revision: data.revision,
      })
      const result = action === 'unlink' ? null : await response.json().catch(() => null)
      if (signal.aborted) return
      if (action === 'start') {
        location.assign(providerLoginUrl(source, result?.url))
      } else if (action === 'targets') {
        if (!Array.isArray(result?.targets) || !result.targets.every(target)) throw new Error(invalid)
        return result.targets
      } else {
        const updated = action === 'select' ? parseConnections(result, owner) : null
        setData(updated)
        selectionSaved = !!updated
        setNotice({
          error: false,
          message:
            action === 'unlink'
              ? source === 'jira'
                ? 'Account disconnected here. Remove IT Assistant from your Atlassian connected apps too.'
                : source === 'calendar'
                  ? 'Account disconnected. Check your Google Account to confirm Calendar access was revoked.'
                  : 'Account disconnected here. Review authorized apps and installations on GitHub.'
              : providers[source] + ' selection saved.',
        })
        notifyTabs()
      }
    } catch (reason) {
      if (!signal.aborted) setNotice({ error: true, message: (reason as Error).message })
    } finally {
      if (!signal.aborted) {
        write.current = null
        setPending(false)
        // Reconcile ambiguous outcomes without replaying a write.
        if (action === 'unlink' || (action === 'select' && !selectionSaved)) void load()
      }
    }
  }

  const provider = (source: Source) => data?.providers.find((row) => row.provider === source)
  return {
    data,
    provider,
    loading,
    error,
    load,
    pending,
    notice,
    clearNotice: () => setNotice(null),
    run,
    returned: returned?.source,
  }
}

export type Connections = ReturnType<typeof useConnections>
