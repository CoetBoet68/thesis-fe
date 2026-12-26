import { memo, useEffect, useRef } from 'react'
import Markdown from 'react-markdown'
import gfm from 'remark-gfm'
import { LoaderCircle, ShieldCheck } from 'lucide-react'
import { Inspector } from './Inspector'
import type { Message } from './api'
import type { Workspace } from './useWorkspace'

const progress = {
  bert: 'Reading your request',
  mapper: 'Preparing the request',
  api: 'Checking the integration',
  llm: 'Writing a reply',
}
const actions: Record<string, string> = {
  '/jira/issues:create': 'Create a Jira issue',
  '/jira/issues/comments:add': 'Add a Jira comment',
  '/github/pulls/comments:create': 'Comment on a GitHub pull request',
  '/gcal/events:create': 'Create a calendar event',
}
const Reply = memo(function Reply({ text }: { text: string }) {
  return (
    <Markdown
      remarkPlugins={[gfm]}
      skipHtml
      disallowedElements={['img']}
      components={{
        a: ({ href, children }) =>
          href && /^https?:\/\//i.test(href) ? (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          ) : (
            <span>{children}</span>
          ),
      }}
    >
      {text}
    </Markdown>
  )
})

function SourceDetails({ message }: { message: Message }) {
  const meta = message.meta
  const mapping = meta?.mapper?.mapping
  if (typeof meta?.shortcut === 'string')
    return <div className="direct">Live results at the time of this request</div>
  if (
    !mapping ||
    !meta?.api ||
    !['/jira/issues:search', '/gcal/events:list', '/github/pulls:list'].includes(meta.api.endpoint ?? '')
  )
    return null
  const filters = Object.entries(mapping).filter(
    ([key, v]) => key !== 'endpoint' && key !== 'calendarId' && v != null && String(v).trim(),
  )
  if (!filters.length) return null
  return (
    <details className="source-details">
      <summary>Search filters</summary>
      {filters.map(([key, v]) => (
        <div key={key}>
          <b>{key.replaceAll('_', ' ')}</b> {Array.isArray(v) ? v.join(', ') : String(v)}
        </div>
      ))}
    </details>
  )
}
export function Conversation({ w, debug }: { w: Workspace; debug: boolean }) {
  const box = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const pending = w.confirmation
  useEffect(() => {
    follow.current = true
  }, [w.activeChat?.id, w.loadingMessages])
  useEffect(() => {
    const el = box.current
    if (el && (follow.current || pending)) el.scrollTop = el.scrollHeight
  }, [w.messages, w.status, pending])
  return (
    <div
      className="conversation"
      ref={box}
      onScroll={(e) => {
        const node = e.currentTarget
        follow.current = node.scrollHeight - node.clientHeight - node.scrollTop < 90
      }}
    >
      <section className="thread" aria-label="Messages">
        {w.loadingMessages && (
          <div role="status" className="empty">
            Loading conversation…
          </div>
        )}
        {!w.loadingMessages && !w.messages.length && !w.error && (
          <div className="empty">Send a message to get started.</div>
        )}
        {w.messages.map((message, i) => {
          const mine = message.role === 'user'
          const prev = w.messages[i - 1]
          const last = i === w.messages.length - 1
          return (
            <article className={mine ? 'mine' : 'reply'} key={message.id ?? 'm' + i}>
              {mine ? (
                <span>{message.content}</span>
              ) : (
                <>
                  <header>
                    <img src="/mark.svg?v=2" alt="" width="26" height="26" />
                    {message.role === 'system' ? 'System' : 'IT Assistant'}
                  </header>
                  <div className="markdown">
                    <Reply text={message.content} />
                  </div>
                  <SourceDetails message={message} />
                  {debug && message.role === 'assistant' && !(w.busy && last) && (
                    <Inspector
                      scope={w.identity}
                      message={message}
                      prompt={prev?.role === 'user' ? prev.content : ''}
                      phases={last ? w.phases : []}
                    />
                  )}
                </>
              )}
            </article>
          )
        })}
        {w.status && (
          <div role="status" className="progress">
            <LoaderCircle className="spin" size={17} />
            {progress[w.status]}…
          </div>
        )}
        {pending && (
          <section className="approval" aria-label="Review action">
            <header>
              <ShieldCheck size={21} />
              {actions[pending.endpoint] ?? 'Review proposed action'}
            </header>
            {pending.destination && (
              <p className="approval-destination">
                Send to <strong>{pending.destination}</strong>
              </p>
            )}
            <p>Check the details before sending. This request expires in five minutes.</p>
            <dl>
              {Object.entries(pending.body).map(([field, value]) => (
                <div key={field}>
                  <dt>{field.replaceAll('_', ' ')}</dt>
                  <dd>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</dd>
                </div>
              ))}
            </dl>
            <div className="buttons">
              <button className="soft" onClick={() => w.confirm(false)} disabled={w.busy}>
                Cancel
              </button>
              <button className="primary" onClick={() => w.confirm(true)} disabled={w.busy}>
                Confirm and send
              </button>
            </div>
          </section>
        )}
      </section>
    </div>
  )
}
