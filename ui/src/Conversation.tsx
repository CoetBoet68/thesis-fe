import { memo, useEffect, useRef } from 'react'
import Markdown from 'react-markdown'
import gfm from 'remark-gfm'
import { LoaderCircle, ShieldCheck } from 'lucide-react'
import { Inspector } from './Inspector'
import type { Confirmation, Message } from './api'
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
// Only build a review link from the structured request the user will actually approve.
function githubComment(payload: Confirmation['body']) {
  const { owner, repo, pull_number, body } = payload
  if (
    typeof owner !== 'string' ||
    !/^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(owner) ||
    typeof repo !== 'string' ||
    !/^[A-Za-z0-9._-]{1,100}$/.test(repo) ||
    repo === '.' ||
    repo === '..' ||
    typeof pull_number !== 'number' ||
    !Number.isSafeInteger(pull_number) ||
    pull_number <= 0 ||
    typeof body !== 'string' ||
    !body.trim()
  )
    return null
  return {
    label: owner + '/' + repo + '#' + pull_number,
    href: 'https://github.com/' + owner + '/' + repo + '/pull/' + pull_number,
    body,
  }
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
  const isComment = pending?.endpoint === '/github/pulls/comments:create'
  const comment = isComment ? githubComment(pending.body) : null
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
                  {last && !w.busy && !pending && message.role === 'assistant' &&
                    message.meta?.clarify === 'github_pulls' && (
                      <div className="pull-choices" role="group" aria-label="Choose a pull request view">
                        {[
                          ['All open PRs', 'List open pull requests'],
                          ['My PRs', 'List my open pull requests'],
                          ['My review queue', 'Which PRs need my review?'],
                        ].map(([label, prompt]) => (
                          <button key={prompt} type="button" onClick={() => void w.send(prompt)}>
                            {label}
                          </button>
                        ))}
                      </div>
                    )}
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
                {isComment ? 'GitHub connection' : 'Send to'} <strong>{pending.destination}</strong>
              </p>
            )}
            <p>{pending.preview || 'Check the details before sending.'} This request expires in five minutes.</p>
            {isComment ? (
              comment ? (
                <dl>
                  <div>
                    <dt>Pull request</dt>
                    <dd>
                      <a href={comment.href} target="_blank" rel="noopener noreferrer">
                        {comment.label}
                      </a>
                    </dd>
                  </div>
                  <div>
                    <dt>Comment</dt>
                    <dd>{comment.body}</dd>
                  </div>
                </dl>
              ) : (
                <p role="alert">
                  Cannot verify the pull request or comment. Cancel and include the repository and pull
                  request number.
                </p>
              )
            ) : (
              <dl>
                {Object.entries(pending.body).map(([field, value]) => (
                  <div key={field}>
                    <dt>{field.replaceAll('_', ' ')}</dt>
                    <dd>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</dd>
                  </div>
                ))}
              </dl>
            )}
            <div className="buttons">
              <button className="soft" onClick={() => w.confirm(false)} disabled={w.busy}>
                Cancel
              </button>
              <button
                className="primary"
                onClick={() => w.confirm(true)}
                disabled={w.busy || (isComment && !comment)}
              >
                Confirm and send
              </button>
            </div>
          </section>
        )}
      </section>
    </div>
  )
}
