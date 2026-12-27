import { useState, useRef, useEffect, useLayoutEffect, type ReactNode, type RefObject } from 'react'
import {
  ArrowUp,
  CalendarDays,
  ChevronRight,
  CircleAlert,
  Ellipsis,
  ClipboardList,
  MessageSquare,
  PanelLeft,
  Pencil,
  Plus,
  Search,
  SquareTerminal,
  UserRound,
  Trash2,
  X,
} from 'lucide-react'
import { useWorkspace, type Workspace } from './useWorkspace'
import { Landscape } from './Landscape'
import { Conversation } from './Conversation'
import { Brand, Digest, providers, sources, type Source } from './Overview'
import type { User } from './Account'
import { Settings } from './Connections'
import { selectedAccount, useConnections } from './useConnections'
import type { Chat } from './api'

type Modal = { type: 'edit' | 'delete'; chat: Chat } | { type: 'account'; source?: Source }
type Editor = RefObject<HTMLTextAreaElement | null>
const examples = {
  jira: ['Jira issues', 'Show me the latest issues in my selected Jira project.'],
  github: ['Pull requests', 'List open pull requests across all accessible repositories in my GitHub space.'],
  calendar: ['My schedule', 'What meetings do I have in the next 7 days?'],
}

function Composer({
  w,
  editor,
  draft,
  available,
  ready,
  change,
}: {
  w: Workspace
  editor: Editor
  draft: string
  available: Source[]
  ready: boolean
  change: (v: string) => void
}) {
  const [shortcut, setShortcut] = useState<Source>()
  const locked = !ready || w.busy || w.loadingMessages || !!w.confirmation
  useLayoutEffect(() => {
    const input = editor.current
    if (input) {
      input.style.height = 'auto'
      input.style.height = input.scrollHeight + 'px'
    }
  }, [editor, draft])
  async function submit() {
    if (locked || !draft.trim()) return
    const saved = draft
    const direct = shortcut && draft === examples[shortcut][1] ? shortcut : undefined
    setShortcut(undefined)
    change('')
    if (!(await w.send(saved, direct))) change(saved)
    requestAnimationFrame(() => editor.current?.focus())
  }
  function insert(item: Source) {
    const prompt = examples[item][1]
    setShortcut(draft.trim() ? undefined : item)
    change(draft.trim() ? [draft.trimEnd(), prompt].join('\n') : prompt)
    editor.current?.focus()
  }
  return (
    <form
      className="composer"
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      <textarea
        aria-label="Message"
        ref={editor}
        rows={1}
        placeholder={
          available.length
            ? 'Ask about your issues, pull requests or meetings…'
            : 'Paste your meeting notes for a private summary…'
        }
        value={draft}
        onChange={(e) => {
          setShortcut(undefined)
          change(e.target.value)
        }}
        maxLength={16000}
        disabled={locked}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            e.preventDefault()
            void submit()
          }
        }}
      />
      <div className="tools">
        {available.map((key) => (
          <button
            type="button"
            className="suggest"
            aria-pressed={key === shortcut && draft === examples[key][1]}
            key={key}
            title={examples[key][1]}
            aria-label={'Suggest ' + examples[key][0]}
            disabled={locked || draft.length + examples[key][1].length + 1 > 16000}
            onClick={() => insert(key)}
          >
            <Brand name={key} />
            <span>{examples[key][0]}</span>
          </button>
        ))}
        {available.length > 1 && !draft.trim() && (
          <button
            type="button"
            className="suggest"
            aria-label="Suggest meeting brief"
            title="Prepare a meeting brief from your connected sources"
            disabled={locked}
            onClick={() => {
              setShortcut(undefined)
              change('Prepare a meeting brief')
              editor.current?.focus()
            }}
          >
            <ClipboardList size={16} />
            <span>Meeting brief</span>
          </button>
        )}
        {draft.length >= 15500 && <small>{16000 - draft.length} left</small>}
        <button
          className="send"
          disabled={locked || !draft.trim()}
          aria-label="Send message"
          title="Send message (Enter)"
        >
          <ArrowUp size={23} strokeWidth={2.5} />
        </button>
      </div>
    </form>
  )
}

function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    dialog.querySelector('input')?.select()
    return () => dialog.close()
  }, [])
  return (
    <dialog
      ref={ref}
      className={title === 'Account settings' ? 'account-dialog' : undefined}
      aria-labelledby="modal-heading"
      onCancel={(e) => {
        e.preventDefault()
        close()
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) close()
      }}
    >
      <div className="dialog-content">
        <header>
          <h2 id="modal-heading">{title}</h2>
          <button className="icon" aria-label="Close dialog" onClick={close}>
            <X size={18} />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  )
}

function Greeting({ name }: { name: string }) {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 60000)
    return () => window.clearInterval(id)
  }, [])
  const h = now.getHours()
  return (
    <div className="greeting">
      <div className="date">
        <CalendarDays size={16} />
        {now.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' })}
      </div>
      <h1>
        Good {h < 12 ? 'morning' : h < 18 ? 'afternoon' : 'evening'}
        {name && (
          <>
            ,<br />
            {name.split(/\s+/)[0]}
          </>
        )}
        <span>.</span>
      </h1>
    </div>
  )
}

export default function App({ user, signOut }: { user: User; signOut: () => Promise<void> }) {
  return <WorkspacePage key={user.id} user={user} signOut={signOut} />
}

function WorkspacePage({ user, signOut }: { user: User; signOut: () => Promise<void> }) {
  const links = useConnections(user.id)
  const revision = links.data?.revision
  const available = sources.filter((source) => selectedAccount(links.provider(source)))
  const connected = available.length > 0
  const w = useWorkspace(connected, user.id, revision)
  const [collapsed, setCollapsed] = useState(false)
  const [mobile, setMobile] = useState(false)
  const [debug, setDebug] = useState(false)
  const [text, setText] = useState({ body: '', revision })
  const [draftWarning, setDraftWarning] = useState(false)
  const draft = text.revision === revision ? text.body : ''
  const setDraft = (body: string) => setText({ body, revision })
  useLayoutEffect(() => {
    if (revision && text.body && text.revision !== revision) {
      setText({ body: '', revision })
      setDraftWarning(true)
    }
  }, [text, revision])
  const [search, setSearch] = useState('')
  const [modal, setModal] = useState<Modal | null>(() =>
    links.returned ? { type: 'account', source: links.returned } : null,
  )
  function settings(source?: Source) {
    setMobile(false)
    links.clearNotice()
    setModal({ type: 'account', source })
  }
  const [name, setName] = useState('')
  const profile = user.name
  const initials = profile
    .split(/\s+/)
    .slice(0, 2)
    .map((s) => Array.from(s)[0])
    .join('')
    .toUpperCase()
  const editor = useRef<HTMLTextAreaElement>(null)
  const filter = useRef<HTMLInputElement>(null)
  const blocked = w.busy || !!w.confirmation
  const active = w.activeChat
  const chats = w.chats.filter((c) => c.name.toLowerCase().includes(search.trim().toLowerCase()))
  useEffect(() => {
    function keys(e: KeyboardEvent) {
      if (modal) return
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCollapsed(false)
        setMobile(window.innerWidth <= 820)
        requestAnimationFrame(() => filter.current?.select())
      }
      if (e.key === 'Escape') setMobile(false)
    }
    function onResize() {
      if (window.innerWidth > 820) setMobile(false)
    }
    window.addEventListener('keydown', keys)
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('keydown', keys)
      window.removeEventListener('resize', onResize)
    }
  }, [modal])
  function open(chat: Chat) {
    setName(chat.name)
    setModal({ type: 'edit', chat })
  }
  function navigate(chat?: Chat) {
    if (blocked) return
    setMobile(false)
    setDraft('')
    setSearch('')
    if (chat) void w.selectChat(chat.id)
    else {
      void w.newChat()
      requestAnimationFrame(() => editor.current?.focus())
    }
  }
  async function edit() {
    if (!modal || !('chat' in modal) || w.busy) return
    const deleting = modal.type === 'delete'
    const ok = deleting ? await w.deleteChat(modal.chat.id) : await w.renameChat(modal.chat.id, name)
    if (ok) {
      if (deleting && active?.id === modal.chat.id) setDraft('')
      setModal(null)
      setSearch('')
    }
  }
  const composer = (
    <Composer
      available={available}
      ready={!!revision && !links.pending}
      key={revision}
      w={w}
      editor={editor}
      draft={draft}
      change={setDraft}
    />
  )
  return (
    <div className={'shell' + (collapsed ? ' collapsed' : '') + (mobile ? ' drawer' : '')}>
      {mobile && <button className="scrim" onClick={() => setMobile(false)} aria-label="Close sidebar" />}
      <aside className="sidebar" aria-label="Chat sidebar">
        <div className="wordmark">
          <img width="34" height="34" src="/mark.svg?v=2" alt="" />
          IT Assistant
          <button className="icon mobile-close" onClick={() => setMobile(false)} aria-label="Hide sidebar">
            <X size={19} />
          </button>
        </div>
        <button className="new primary" disabled={blocked} onClick={() => navigate()}>
          <Plus size={19} strokeWidth={2.3} />
          New chat
        </button>
        <label className="search">
          <Search size={17} />
          <input
            type="search"
            placeholder="Search chats"
            ref={filter}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            aria-label="Search chats"
          />
          {!search && <kbd>⌘ K</kbd>}
        </label>
        <div className="label">{search ? 'Search results' : 'Recent chats'}</div>
        <nav className="chat-list" aria-label="Recent chats">
          {w.loadingChats ? (
            <p>Loading chats…</p>
          ) : chats.length === 0 ? (
            <p>{search ? 'No matching chats' : 'Your chats will appear here.'}</p>
          ) : (
            chats.map((chat) => (
              <div key={chat.id} className={'chat-link' + (chat.id === active?.id ? ' current' : '')}>
                <button
                  disabled={blocked}
                  onClick={() => navigate(chat)}
                  aria-current={chat.id === active?.id}
                  title={chat.name}
                >
                  <MessageSquare size={16} />
                  <span>{chat.name}</span>
                </button>
                <button
                  className="more"
                  aria-label={'Manage ' + chat.name}
                  onClick={() => open(chat)}
                  disabled={blocked}
                >
                  <Ellipsis size={17} />
                </button>
              </div>
            ))
          )}
        </nav>
        <div className="connections">
          <div className="label">Connections</div>
          {sources.map((key) => {
            const selected = selectedAccount(links.provider(key))
            const status = !links.data
              ? links.loading
                ? 'Checking'
                : 'Unavailable'
              : selected
                ? 'Connected'
                : 'Not connected'
            return (
              <button key={key} onClick={() => settings(key)} title={providers[key] + ' connections'}>
                <Brand name={key} />
                <span className="sidebar-source">
                  {providers[key]}
                  {selected?.target && <small>{selected.target.label}</small>}
                </span>
                <span
                  className={'dot ' + (selected ? 'ok' : !links.data ? 'loading' : 'unavailable')}
                  aria-label={status}
                />
              </button>
            )
          })}
        </div>
      </aside>
      <main inert={mobile}>
        <div className="topbar">
          <button
            aria-label="Toggle sidebar"
            className="icon"
            onClick={() => (window.innerWidth <= 820 ? setMobile(!mobile) : setCollapsed(!collapsed))}
          >
            <PanelLeft size={19} />
          </button>
          <span className="divider" />
          <button className="crumb" onClick={() => navigate()} disabled={!active || blocked}>
            Workspace
          </button>
          {active && (
            <>
              <ChevronRight size={15} />
              <button
                className="chat-title"
                disabled={blocked}
                title="Manage this chat"
                onClick={() => open(active)}
              >
                <span>{active.name}</span>
                <Pencil size={14} />
              </button>
            </>
          )}
          <div className="top-actions">
            {user.is_owner && (
              <>
                <button
                  role="switch"
                  aria-checked={debug}
                  aria-label="Debug mode"
                  title="Show diagnostics and training tools in chats"
                  className="debug"
                  onClick={() => setDebug(!debug)}
                >
                  <SquareTerminal size={17} />
                  <span>Debug mode</span>
                  <i />
                </button>
                <span className="divider" />
              </>
            )}
            <button
              className="avatar"
              aria-label="Account settings"
              title="Account settings"
              onClick={() => settings()}
            >
              {initials || <UserRound size={17} />}
            </button>
          </div>
        </div>
        {links.error && (
          <div role="alert" className="alert">
            <CircleAlert size={18} /> Could not verify connections. {links.error}
            <button type="button" className="soft" onClick={() => void links.load()}>
              Retry
            </button>
          </div>
        )}
        {draftWarning && (
          <div role="alert" className="alert">
            <CircleAlert size={18} /> Connections changed. The previous draft was cleared to avoid sending it
            to the wrong account.
            <button className="icon" aria-label="Dismiss draft notice" onClick={() => setDraftWarning(false)}>
              <X size={17} />
            </button>
          </div>
        )}
        {w.error && (
          <div role="alert" className="alert">
            <CircleAlert size={18} />
            {w.error}
            <button className="icon" aria-label="Dismiss error" onClick={w.dismissError}>
              <X size={17} />
            </button>
          </div>
        )}
        {!active ? (
          <div className="scroll">
            <div className="page">
              <section className="hero">
                <Landscape />
                <Greeting name={profile} />
                {composer}
              </section>
              {connected ? (
                <Digest w={w} available={available} settings={settings} />
              ) : !links.data ? (
                links.loading && <p className="link-loading">Checking connections…</p>
              ) : (
                <section className="digest member-help">
                  <h2>Private meeting notes</h2>
                  <p>
                    Paste a transcript above to summarise it, or connect a service to work with your own
                    issues, pull requests and meetings.
                  </p>
                  <div className="link-starts">
                    {sources.map((key) => (
                      <button key={key} className="soft" onClick={() => settings(key)}>
                        <Brand name={key} />
                        Set up {providers[key]}
                      </button>
                    ))}
                  </div>
                </section>
              )}
            </div>
          </div>
        ) : (
          <>
            <Conversation w={w} debug={debug} />
            {!w.confirmation && (
              <div className="dock">
                {composer}
                <div className="hint">Enter to send &nbsp;·&nbsp; Shift + Enter for a new line</div>
              </div>
            )}
          </>
        )}
      </main>
      {modal && (
        <Dialog
          title={
            modal.type === 'account'
              ? 'Account settings'
              : modal.type === 'edit'
                ? 'Manage chat'
                : 'Delete chat?'
          }
          close={() => {
            if ('chat' in modal ? !w.busy : !links.pending) setModal(null)
          }}
        >
          {!('chat' in modal) ? (
            <Settings
              user={user}
              signOut={signOut}
              connections={links}
              initial={modal.source}
              locked={
                blocked
                  ? 'Finish the current request or review the pending action before changing connections.'
                  : draft.trim()
                    ? 'Send or clear your draft before changing connections.'
                    : ''
              }
            />
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault()
                void edit()
              }}
            >
              {modal.type === 'edit' ? (
                <label>
                  Chat name
                  <input
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    required
                    maxLength={255}
                    disabled={w.busy}
                  />
                </label>
              ) : (
                <p>This will permanently delete “{modal.chat.name}” and its messages.</p>
              )}
              {w.error && <p role="alert">{w.error}</p>}
              <div className="buttons">
                {modal.type === 'edit' ? (
                  <>
                    <button
                      type="button"
                      className="remove"
                      disabled={w.busy}
                      onClick={() => setModal({ type: 'delete', chat: modal.chat })}
                    >
                      <Trash2 size={16} />
                      Delete
                    </button>
                    <button className="primary" type="submit" disabled={!name.trim() || w.busy}>
                      Save name
                    </button>
                  </>
                ) : (
                  <>
                    <button className="soft" type="button" disabled={w.busy} onClick={() => setModal(null)}>
                      Cancel
                    </button>
                    <button className="danger" type="submit" disabled={w.busy}>
                      Delete chat
                    </button>
                  </>
                )}
              </div>
            </form>
          )}
        </Dialog>
      )}
    </div>
  )
}
