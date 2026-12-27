import { useEffect, useLayoutEffect, useState, useSyncExternalStore } from 'react'
import * as api from './api'
import type { Chat, Message, PhaseName, Phase, Confirmation, Overview } from './api'

type State = {
  chats: Chat[]
  activeChat: Chat | null
  messages: Message[]
  phases: Phase[]
  status: PhaseName | null
  confirmation: Confirmation | null
  overview: Overview
  busy: boolean
  loadingChats: boolean
  loadingMessages: boolean
  loadingOverview: boolean
  error: string | null
  overviewError: string | null
}

const blank = {
  activeChat: null,
  messages: [],
  phases: [],
  status: null,
  confirmation: null,
  error: null,
  loadingMessages: false,
}

function reason(error: unknown) {
  return error instanceof Error ? error.message : 'An unexpected workspace error occurred.'
}

function recent(chat: Chat) {
  return Date.parse(chat.last_activity_at || chat.created_at || '') || 0
}

// One controller per hook. Guards read the current state synchronously, including
// two clicks in the same render and callbacks captured before a chat switch.
function createWorkspace(connected: boolean, userId: string, revision?: string) {
  const identity = { userId }
  const scope = () => ({ userId, revision })
  let state: State = {
    ...blank,
    chats: [],
    loadingChats: true,
    busy: false,
    overview: { jira: null, github: null, calendar: null },
    loadingOverview: connected,
    overviewError: null,
  }
  const listeners = new Set<() => void>()
  function update(patch: Partial<State>) {
    state = { ...state, ...patch }
    listeners.forEach((listener) => listener())
  }

  let chatList: AbortController | undefined
  let history: AbortController | undefined
  let overview: AbortController | undefined
  let mutation: AbortController | undefined
  let historyFailed = false

  async function loadChats() {
    chatList?.abort()
    chatList = new AbortController()
    const { signal } = chatList
    try {
      const chats = await api.getChats(signal, identity)
      if (signal.aborted) return
      chats.sort((a, b) => recent(b) - recent(a))
      const current = chats.find((c) => c.id === state.activeChat?.id)
      // A list read may lag behind the just-created chat.
      if (state.activeChat && !current) chats.unshift(state.activeChat)
      update({ chats, activeChat: current ?? state.activeChat })
    } catch (error) {
      if (!signal.aborted) update({ error: state.error ?? 'Could not load chats. ' + reason(error) })
    } finally {
      if (!signal.aborted) update({ loadingChats: false })
    }
  }

  async function refreshOverview() {
    if (!connected || !revision) return false
    overview?.abort()
    overview = new AbortController()
    const { signal } = overview
    update({ loadingOverview: true, overviewError: null })
    try {
      const result = await api.getOverview(signal, scope())
      if (signal.aborted) return false
      update({ overview: result })
      return true
    } catch (error) {
      if (!signal.aborted) update({ overviewError: 'Could not refresh the overview. ' + reason(error) })
      return false
    } finally {
      if (!signal.aborted) update({ loadingOverview: false })
    }
  }

  async function loadMessages(chat: Chat, recover = false) {
    history?.abort()
    history = new AbortController()
    const { signal } = history
    historyFailed = false
    update({ ...(recover ? {} : blank), activeChat: chat, loadingMessages: true })
    try {
      const messages = await api.getMessages(chat.id, signal, identity)
      if (signal.aborted) return false
      update({ messages })
      return true
    } catch (error) {
      if (!signal.aborted) {
        historyFailed = true
        update({
          error: (state.error ? state.error + ' ' : '') + 'Could not load messages. ' + reason(error),
        })
      }
      return false
    } finally {
      if (!signal.aborted) update({ loadingMessages: false })
    }
  }

  const locked = () => state.busy || state.confirmation !== null

  async function selectChat(id: number) {
    const chat = state.chats.find((c) => c.id === id)
    if (!chat || locked()) return false
    return loadMessages(chat)
  }

  async function newChat() {
    if (locked()) return false
    history?.abort()
    historyFailed = false
    update(blank)
    return true
  }

  // The write lock covers chat creation, streaming and reconciliation after failure.
  async function write(action: (signal: AbortSignal) => Promise<void>) {
    if (state.busy) return false
    mutation = new AbortController()
    const { signal } = mutation
    chatList?.abort()
    update({ busy: true, error: null, loadingChats: false })
    try {
      await action(signal)
      return !signal.aborted
    } catch (error) {
      if (!signal.aborted) {
        update({ error: reason(error) })
        // Even a lost response to a create request can leave a real chat.
        void loadChats()
      }
      return false
    } finally {
      if (!signal.aborted) update({ busy: false, status: null })
    }
  }

  async function renameChat(id: number, name: string) {
    if (locked() || !state.chats.some((c) => c.id === id)) return false
    name = name.trim()
    if (!name || name.length > 255) {
      update({ error: 'Use a chat name between 1 and 255 characters.' })
      return false
    }
    return write(async (signal) => {
      const updated = await api.renameChat(id, name, signal, identity)
      if (!signal.aborted)
        update({
          chats: state.chats.map((c) => (c.id === id ? updated : c)),
          activeChat: state.activeChat?.id === id ? updated : state.activeChat,
        })
    })
  }

  async function deleteChat(id: number) {
    if (locked() || !state.chats.some((c) => c.id === id)) return false
    return write(async (signal) => {
      await api.deleteChat(id, signal, identity)
      if (signal.aborted) return
      const selected = state.activeChat?.id === id
      if (selected) {
        history?.abort()
        historyFailed = false
      }
      update({ ...(selected ? blank : {}), chats: state.chats.filter((c) => c.id !== id) })
    })
  }

  async function stream(
    chat: Chat,
    input: { prompt: string; shortcut?: keyof Overview } | { token: string; approve: boolean },
    signal: AbortSignal,
  ) {
    const base = state.messages
    let content = ''
    try {
      for await (const event of api.streamChat(chat.id, input, signal, scope())) {
        if (signal.aborted) return
        switch (event.type) {
          case 'status':
            update({ status: event.phase })
            break
          case 'phase': {
            const { phase, request, response, ms } = event
            update({ phases: [...state.phases, { phase, request, response, ms }] })
            break
          }
          case 'delta':
            content += event.text
            update({ messages: [...base, { role: 'assistant', content }] })
            break
          case 'done':
            update({ messages: [...base, event.message] })
            return
          case 'error':
            throw new Error(event.message)
          case 'confirm': {
            const { token, endpoint, body, destination, preview } = event
            update({
              confirmation: { token, endpoint, body, ...(destination ? { destination } : {}),
                ...(typeof preview === 'string' && preview ? { preview } : {}) },
              messages: base,
            })
            return
          }
        }
      }
    } catch (error) {
      if (signal.aborted) return
      // The server might already have persisted the question or performed an
      // approved action. Read back the saved turn, never replay a POST.
      const warning =
        'approve' in input && input.approve ? ' Check the provider before repeating this action.' : ''
      update({ messages: base, status: null, error: reason(error) + warning })
      await loadMessages(chat, true)
      throw new Error(state.error ?? reason(error))
    }
  }

  async function send(text: string, shortcut?: keyof Overview) {
    const prompt = text.trim()
    if (!revision || locked() || state.loadingMessages || !prompt) return false
    if (historyFailed) {
      update({ error: 'Reopen this chat to load its history before sending a message.' })
      return false
    }
    return write(async (signal) => {
      let chat = state.activeChat
      if (!chat) {
        const name = Array.from(prompt.replace(/\s+/g, ' ')).slice(0, 72).join('')
        chat = await api.createChat(name, signal, identity)
        if (signal.aborted) return
      }
      update({
        activeChat: chat,
        chats: [chat, ...state.chats.filter((c) => c.id !== chat.id)],
        messages: [...state.messages, { role: 'user', content: prompt }],
        phases: [],
        status: shortcut ? 'api' : 'bert',
      })
      await stream(chat, { prompt, shortcut }, signal)
      if (!signal.aborted) void loadChats()
    })
  }

  async function confirm(approve: boolean) {
    const { activeChat, confirmation } = state
    if (!revision || state.busy || !activeChat || !confirmation) return false
    const { token } = confirmation
    return write(async (signal) => {
      update({ confirmation: null, status: approve ? 'api' : null })
      await stream(activeChat, { token, approve }, signal)
      if (signal.aborted) return
      void loadChats()
      if (approve && !signal.aborted) void refreshOverview()
    })
  }

  function setConnections(enabled: boolean, next?: string) {
    if (connected === enabled && revision === next) return
    const changed = Boolean(revision && revision !== next)
    connected = enabled
    revision = next
    overview?.abort()
    // A previous account's stream or approval must never continue under new credentials.
    const interrupted = changed && (state.busy || state.confirmation)
    if (interrupted) mutation?.abort()
    update({
      overview: { jira: null, github: null, calendar: null },
      loadingOverview: enabled,
      overviewError: null,
      ...(changed ? { confirmation: null, status: null, phases: [], busy: false } : {}),
      ...(interrupted
        ? { error: 'Connections changed. Check the saved conversation before trying again.' }
        : {}),
    })
    if (interrupted) {
      void loadChats()
      if (state.activeChat) void loadMessages(state.activeChat, true)
    }
    if (enabled) void refreshOverview()
  }

  function start() {
    // Let React's development-only setup/cleanup cycle finish before fetching.
    let active = true
    queueMicrotask(() => {
      if (active) {
        void loadChats()
        if (connected) void refreshOverview()
      }
    })
    return () => {
      active = false
      chatList?.abort()
      history?.abort()
      overview?.abort()
      mutation?.abort()
    }
  }

  return {
    start,
    setConnections,
    identity,
    snapshot: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
    actions: {
      selectChat,
      newChat,
      renameChat,
      deleteChat,
      send,
      confirm,
      refreshOverview,
      dismissError: () => update({ error: null, overviewError: null }),
    },
  }
}

export function useWorkspace(connected: boolean, userId: string, revision?: string) {
  const [workspace] = useState(() => createWorkspace(connected, userId, revision))
  const state = useSyncExternalStore(workspace.subscribe, workspace.snapshot)
  useEffect(workspace.start, [workspace])
  useLayoutEffect(() => workspace.setConnections(connected, revision), [workspace, connected, revision])
  return {
    ...state,
    identity: workspace.identity,
    error: state.error ?? state.overviewError,
    ...workspace.actions,
  }
}

export type Workspace = ReturnType<typeof useWorkspace>
