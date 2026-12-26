import { useState, type ReactNode } from 'react'
import { ArrowUpRight, CalendarDays, Check, ChevronRight, GitPullRequest, RefreshCw } from 'lucide-react'
import type { Overview, OverviewItem } from './api'
import type { Workspace } from './useWorkspace'

export const providers = { jira: 'Jira', github: 'GitHub', calendar: 'Google Calendar' }
export type Source = keyof Overview
export const sources = Object.keys(providers) as Source[]
export function Brand({ name }: { name: Source }) {
  return (
    <svg className="brand" width="19" height="19" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      {name === 'jira' ? (
        <>
          <path
            d="M22.8 1.8H10.6a5.5 5.5 0 0 0 5.5 5.5h2.3v2.2a5.5 5.5 0 0 0 5.4 5.5V2.8a1 1 0 0 0-1-1"
            fill="#2684ff"
          />
          <path
            d="M17.3 7.3H5.1a5.5 5.5 0 0 0 5.5 5.5h2.2V15a5.5 5.5 0 0 0 5.5 5.5V8.3a1 1 0 0 0-1-1"
            fill="#1265e5"
          />
          <path
            d="M11.8 12.8H0a5.4 5.4 0 0 0 5.4 5.4h2.1v.5a5.3 5.3 0 0 0 5.3 5.3V13.8a1 1 0 0 0-1-1"
            fill="#074bb8"
          />
        </>
      ) : name === 'github' ? (
        <path
          fill="currentColor"
          d="M12 .5a11.8 11.8 0 0 0-3.73 23c.6.1.82-.25.82-.57v-2.2c-3.33.72-4.03-1.42-4.03-1.42-.55-1.39-1.33-1.76-1.33-1.76-1.08-.74.08-.73.08-.73 1.2.09 1.84 1.24 1.84 1.24 1.07 1.83 2.8 1.3 3.48 1 .11-.78.42-1.31.76-1.61-2.66-.3-5.46-1.33-5.46-5.91 0-1.31.47-2.38 1.24-3.22-.12-.3-.54-1.52.12-3.18 0 0 1.01-.32 3.3 1.23a11.5 11.5 0 0 1 6 0c2.29-1.55 3.3-1.23 3.3-1.23.66 1.66.24 2.88.12 3.18a4.62 4.62 0 0 1 1.24 3.22c0 4.6-2.8 5.6-5.47 5.9.43.38.81 1.1.81 2.21v3.28c0 .32.22.68.83.57A11.8 11.8 0 0 0 12 .5"
        />
      ) : (
        <>
          <rect x="1" y="1" width="22" height="22" rx="3" fill="#4285f4" />
          <path fill="#fff" d="M5 5h14v14H5Z" />
          <path fill="#34a853" d="M1 19h18v4H4a3 3 0 0 1-3-3Z" />
          <path fill="#fbbc04" d="M19 1h1a3 3 0 0 1 3 3v15h-4Z" />
          <path fill="#ea4335" d="M19 19h4l-4 4Z" />
          <path fill="#fff" d="M19 23l4-4v4Z" />
          <text x="12" y="15.8" textAnchor="middle" fill="#1967d2" fontSize="10.5" fontWeight="800">
            31
          </text>
        </>
      )}
    </svg>
  )
}

function Row({ item, children }: { item: OverviewItem; children: ReactNode }) {
  return item.url ? (
    <a
      href={item.url}
      className="entry"
      target="_blank"
      rel="noopener noreferrer"
      title={item.title + ' · Open in new tab'}
    >
      {children}
      <ArrowUpRight size={16} className="exit" />
    </a>
  ) : (
    <div className="entry" title={item.title}>
      {children}
    </div>
  )
}

function Issue({ item, jira }: { item: OverviewItem; jira: boolean }) {
  const state = item.status.toLowerCase()
  const tone = ['done', 'resolved', 'open', 'complete'].includes(state)
    ? 'green'
    : ['in progress', 'idea'].includes(state)
      ? 'blue'
      : 'gray'
  return (
    <Row item={item}>
      {jira ? (
        <span className="issue-icon">
          <Check size={12} strokeWidth={3.5} />
        </span>
      ) : (
        <GitPullRequest size={17} color="#14865b" />
      )}
      <span className={jira ? 'issue-name' : 'issue-name pull-request-name'}>
        <b>{item.id}</b>
        <span>{item.title}</span>
      </span>
      {item.status && <span className={'badge ' + tone}>{item.status}</span>}
    </Row>
  )
}

function localTime(raw?: string | null) {
  if (!raw) return
  const date = new Date(raw.length === 10 ? raw + 'T00:00:00' : raw)
  return isNaN(date.getTime()) ? undefined : date
}
const hour = (date: Date) => date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
const day = (date: Date) =>
  date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })

function Agenda({ items }: { items: OverviewItem[] }) {
  return items.map((item, index) => {
    const start = localTime(item.start),
      end = localTime(item.end)
    const previous = localTime(items[index - 1]?.start)
    const first = start && start.toDateString() !== previous?.toDateString()
    return (
      <div key={item.id}>
        {first && <div className="day">{day(start)}</div>}
        <Row item={item}>
          <span className="event">
            <span>{item.title}</span>
            <time>
              {!start
                ? 'Time unavailable'
                : item.start?.length === 10
                  ? 'All day'
                  : hour(start) +
                    (end ? ' – ' + (day(start) === day(end) ? '' : day(end) + ' ') + hour(end) : '')}
            </time>
          </span>
        </Row>
      </div>
    )
  })
}

type Selection = { available: Source[]; settings: (source: Source) => void }
function Feed({ name, w, available, settings }: { name: Source; w: Workspace } & Selection) {
  if (!available.includes(name))
    return (
      <div className="empty">
        Choose an account to see {providers[name]} here.
        <button onClick={() => settings(name)}>
          Set up {providers[name]} <ChevronRight size={15} />
        </button>
      </div>
    )
  const items = w.overview[name]
  if (!items)
    return w.loadingOverview ? (
      <div className="loader" aria-label="Loading items">
        <i />
        <i />
        <i />
      </div>
    ) : (
      <div className="empty">
        {providers[name]} is unavailable.
        <button onClick={w.refreshOverview}>
          Try again <ChevronRight size={15} />
        </button>
      </div>
    )
  if (!items.length)
    return (
      <div className="empty">
        {name === 'calendar'
          ? 'No events in the next seven days.'
          : name === 'jira'
            ? 'No recent Jira tasks.'
            : 'No open pull requests across accessible repositories.'}
      </div>
    )
  if (name === 'calendar') return <Agenda items={items} />
  return items.map((item, i) => <Issue key={item.id || i} item={item} jira={name === 'jira'} />)
}

export function Digest({ w, available, settings }: { w: Workspace } & Selection) {
  const [tab, select] = useState<'jira' | 'github'>(
    available.includes('jira') || !available.includes('github') ? 'jira' : 'github',
  )
  return (
    <section className="digest">
      <div className="section-title">
        <h2>At a glance</h2>
        <button onClick={w.refreshOverview} disabled={w.loadingOverview} className="refresh">
          <RefreshCw size={15} className={w.loadingOverview ? 'spin' : ''} />
          Refresh
        </button>
      </div>
      <div className="panels">
        <section className="card tickets">
          <div className="card-head" role="group" aria-label="Work feed">
            {(['jira', 'github'] as const).map((key) => (
              <button key={key} aria-pressed={tab === key} onClick={() => select(key)}>
                <Brand name={key} />
                {key === 'jira' ? 'Jira issues' : 'Pull requests'}
                {available.includes(key) && w.overview[key] && <small>{w.overview[key].length}</small>}
              </button>
            ))}
          </div>
          <Feed name={tab} w={w} available={available} settings={settings} />
        </section>
        <section className="card agenda">
          <div className="card-head">
            <Brand name="calendar" />
            Upcoming
            <span className="period">
              <CalendarDays size={14} />
              Next 7 days
            </span>
          </div>
          <Feed name="calendar" w={w} available={available} settings={settings} />
        </section>
      </div>
    </section>
  )
}
