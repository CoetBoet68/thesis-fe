import { useState } from 'react'
import {
  ArrowUpRight,
  Check,
  ChevronDown,
  Link2,
  LoaderCircle,
  RefreshCw,
  Unlink,
  UserRound,
} from 'lucide-react'
import { AccountSettings, type User } from './Account'
import { Brand, providers, sources, type Source } from './Overview'
import {
  githubInstallation,
  selectedAccount,
  type Connections,
  type LinkedAccount,
  type Target,
} from './useConnections'
import './Connections.css'

const nouns = { github: 'GitHub space', jira: 'project', calendar: 'calendar' }
const descriptions = {
  github:
    'Choose a GitHub space, either a personal account or an organization. Pull requests span every repository you and the app can access there.',
  jira: 'Choose a project to search and update issues.',
  calendar: 'Choose a calendar to read and schedule meetings.',
}

function GrantNotice({ source }: { source: Source }) {
  if (source === 'jira')
    return (
      <p>
        Disconnecting removes the local link. Also remove IT Assistant from your{' '}
        <a href="https://id.atlassian.com/manage-profile/apps" target="_blank" rel="noopener noreferrer">
          Atlassian connected apps
        </a>
        .
      </p>
    )
  if (source === 'calendar')
    return (
      <p>
        Disconnecting removes the local link and requests revocation of this app’s Calendar access for this
        Google account. Check your Google Account to verify removal.
      </p>
    )
  return (
    <p>
      Access from this workspace will stop. Review authorized apps and installations on GitHub to revoke
      access there too.
    </p>
  )
}

function AccountRow({
  account,
  source,
  connections,
  locked,
}: {
  account: LinkedAccount
  source: Source
  connections: Connections
  locked: boolean
}) {
  const [unlink, setUnlink] = useState(false)
  const [choices, setChoices] = useState<Target[] | null>(null)
  const [selected, setSelected] = useState('')
  const [fetching, setFetching] = useState(false)
  const noun = nouns[source]
  const configured = connections.provider(source)?.configured
  const active = selectedAccount(connections.provider(source)) === account
  const disabled = locked || connections.pending

  async function discover() {
    setFetching(true)
    const result = await connections.run(source, 'targets', account)
    setFetching(false)
    if (result) {
      setChoices(result)
      const current = account.target?.id
      setSelected(current && result.some((option) => option.id === current) ? current : '')
    }
  }

  return (
    <section className={'linked-account' + (active ? ' is-active' : '')} aria-label={account.label}>
      <div className="linked-heading">
        <strong>{account.label}</strong>
        {active && (
          <span>
            <Check size={13} />
            Active
          </span>
        )}
      </div>
      <p>
        {account.reconnect
          ? 'Reconnect to restore access.'
          : (account.target?.label ?? 'Choose a ' + noun + ' to start using this account.')}
      </p>
      {unlink ? (
        <div className="unlink-review">
          <strong>Disconnect {account.label}?</strong>
          <GrantNotice source={source} />
          <div className="link-actions">
            <button type="button" className="soft" disabled={disabled} onClick={() => setUnlink(false)}>
              Cancel
            </button>
            <button
              type="button"
              className="danger"
              disabled={disabled}
              onClick={() => void connections.run(source, 'unlink', account)}
            >
              Disconnect account
            </button>
          </div>
        </div>
      ) : choices ? (
        <form
          className="target-picker"
          onSubmit={(event) => {
            event.preventDefault()
            if (selected && !disabled && choices.some((choice) => choice.id === selected)) {
              void connections.run(source, 'select', account, selected)
            }
          }}
        >
          {choices.length > 0 ? (
            <label>
              <span>{noun}</span>
              <select
                value={selected}
                required
                disabled={disabled}
                onChange={(event) => setSelected(event.target.value)}
              >
                <option value="">Select a {noun}</option>
                {choices.map((option) => (
                  <option key={option.id} value={option.id}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          ) : source === 'github' ? (
            <p>
              No GitHub spaces found. Install the app on your account or organization, then refresh this list.
            </p>
          ) : (
            <p>
              No available {noun}s. Check access in {providers[source]} and refresh.
            </p>
          )}
          <div className="link-actions">
            <button type="button" disabled={disabled} onClick={() => void discover()}>
              <RefreshCw size={15} className={fetching ? 'spin' : ''} />
              Refresh list
            </button>
            <button type="button" disabled={disabled} className="soft" onClick={() => setChoices(null)}>
              Cancel
            </button>
            {choices.length > 0 && (
              <button
                className="primary"
                type="submit"
                disabled={disabled || !selected || (active && account.target?.id === selected)}
              >
                Use {noun}
              </button>
            )}
          </div>
        </form>
      ) : (
        <div className="link-actions">
          {account.reconnect && configured && (
            <button
              type="button"
              className="soft"
              disabled={disabled}
              onClick={() => void connections.run(source, 'start')}
            >
              Reconnect <ArrowUpRight size={14} />
            </button>
          )}
          {!active && !account.reconnect && configured && account.target && (
            <button
              type="button"
              className="primary"
              disabled={disabled}
              onClick={() => void connections.run(source, 'select', account, account.target?.id)}
            >
              Use account
            </button>
          )}
          {configured && !account.reconnect && (
            <button type="button" className="soft" disabled={disabled} onClick={() => void discover()}>
              {fetching ? <LoaderCircle size={15} className="spin" /> : <ChevronDown size={15} />}
              {account.target ? 'Change ' : 'Choose '}
              {noun}
            </button>
          )}
          <button
            type="button"
            className="unlink-button"
            disabled={disabled}
            onClick={() => {
              connections.clearNotice()
              setUnlink(true)
            }}
          >
            <Unlink size={14} />
            Disconnect
          </button>
        </div>
      )}
    </section>
  )
}

export function Settings({
  user,
  signOut,
  connections,
  initial,
  locked,
}: {
  user: User
  signOut: () => Promise<void>
  connections: Connections
  initial?: Source
  locked: string
}) {
  const [source, setSource] = useState<Source>(initial ?? 'github')
  const [linking, setLinking] = useState(!!initial)
  const { pending, loading, notice, error } = connections
  const provider = connections.provider(source)
  const installUrl = githubInstallation(provider)

  return (
    <>
      <div role="group" aria-label="Settings section" className="settings-pages">
        <button type="button" disabled={pending} aria-pressed={!linking} onClick={() => setLinking(false)}>
          <UserRound size={16} />
          Profile
        </button>
        <button type="button" disabled={pending} aria-pressed={linking} onClick={() => setLinking(true)}>
          <Link2 size={16} />
          Connections
        </button>
      </div>
      {!linking ? (
        <AccountSettings user={user} signOut={signOut} />
      ) : (
        <section className="personal-connections" aria-label="Personal connections">
          <div className="connection-sources" role="group" aria-label="Service">
            {sources.map((key) => (
              <button
                key={key}
                type="button"
                disabled={pending}
                aria-pressed={source === key}
                onClick={() => {
                  setSource(key)
                  connections.clearNotice()
                }}
              >
                <Brand name={key} />
                {key === 'calendar' ? 'Calendar' : providers[key]}
              </button>
            ))}
          </div>
          <div className="connection-summary">
            <strong>{providers[source]}</strong>
            <button
              className="refresh"
              type="button"
              disabled={pending || loading}
              onClick={() => {
                connections.clearNotice()
                void connections.load()
              }}
            >
              <RefreshCw size={14} className={loading ? 'spin' : ''} />
              Refresh accounts
            </button>
          </div>
          <p>
            {descriptions[source]}
            {source !== 'github' && ' Only the active selection is used.'}
          </p>
          {source === 'github' && provider?.configured && (
            <div className="github-install">
              When installing the app on GitHub, choose <strong>All repositories</strong> for the whole space
              or <strong>Selected repositories</strong> to limit access.
              {installUrl && (
                <a href={installUrl} target="_blank" rel="noopener noreferrer">
                  Install on GitHub <ArrowUpRight size={14} />
                </a>
              )}
            </div>
          )}
          {source === 'github' && provider?.accounts.length ? (
            <p className="github-comment-tip">
              For comments, include the repository and pull request number.{' '}
              <code>Comment on owner/repo#5: Looks good.</code>
            </p>
          ) : null}
          {error && <div role="alert">{error}</div>}
          {locked && <div className="connection-locked">{locked}</div>}
          {notice && <div role={notice.error ? 'alert' : 'status'}>{notice.message}</div>}
          {loading && !provider && <p role="status">Checking your accounts…</p>}
          {provider && (
            <>
              {provider.accounts.map((account) => (
                <AccountRow
                  account={account}
                  connections={connections}
                  source={source}
                  locked={!!locked}
                  key={JSON.stringify([source, account.id, connections.data!.revision])}
                />
              ))}
              {!provider.accounts.length && (
                <div className="no-accounts">No {providers[source]} account linked.</div>
              )}
              {provider.configured ? (
                <button
                  type="button"
                  className="primary connect-service"
                  disabled={!!locked || pending}
                  onClick={() => void connections.run(source, 'start')}
                >
                  <Link2 size={16} />
                  {provider.accounts.length > 0
                    ? 'Connect another ' + providers[source] + ' account'
                    : 'Connect ' + providers[source]}
                  <ArrowUpRight size={16} />
                </button>
              ) : (
                <p className="service-disabled">
                  New {providers[source]} connections are unavailable. Ask the workspace owner to enable them.
                </p>
              )}
            </>
          )}
        </section>
      )}
    </>
  )
}
