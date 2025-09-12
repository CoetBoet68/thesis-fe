import React, { useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import type { Fact } from '../api/facts';
import { fetchRandomFact } from '../api/facts';

type Msg = { id: string; role: 'user' | 'assistant'; text: string; ts: number };

export default function Chat() {
  const [messages, setMessages] = useState<Msg[]>(() => [
    {
      id: globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2),
      role: 'assistant',
      text: "Welcome, I'm stupid AF right now, I'll just reply in useless facts",
      ts: Date.now(),
    },
  ]);

  const [input, setInput] = useState('');
  const listRef = useRef<HTMLDivElement>(null);

  const { mutate, isPending } = useMutation<Fact, Error>({
    mutationFn: fetchRandomFact,
    onSuccess: (fact) => {
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          text: `${fact.fact}  (source: ${fact.source})`,
          ts: Date.now(),
        },
      ]);
      scrollToBottom();
    },
    onError: (err) => {
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          text: `Error fetching fact: ${err.message}`,
          ts: Date.now(),
        },
      ]);
      scrollToBottom();
    },
  });

  function scrollToBottom() {
    requestAnimationFrame(() => {
      listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: 'smooth' });
    });
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed) return;

    setMessages((prev) => [
      ...prev,
      { id: crypto.randomUUID(), role: 'user', text: trimmed, ts: Date.now() },
    ]);
    setInput('');
    mutate();
  }

  return (
    <div className="chat">
      <div className="chat__pane" ref={listRef}>
        {messages.map((m) => (
          <Bubble key={m.id} role={m.role} text={m.text} ts={m.ts} />
        ))}
        {isPending && <Bubble role="assistant" text="Thinking…" ts={Date.now()} pending />}
      </div>

      <form className="chat__inputbar" onSubmit={handleSubmit}>
        <input
          className="chat__input"
          placeholder="Type a message…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          autoFocus
        />
        <button className="chat__send" type="submit" disabled={isPending || !input.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}

function Bubble(props: {
  role: 'user' | 'assistant';
  text: string;
  ts: number;
  pending?: boolean;
}) {
  const time = new Date(props.ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const cls = `bubble ${props.role === 'user' ? 'bubble--user' : 'bubble--ai'} ${props.pending ? 'bubble--pending' : ''}`;
  return (
    <div className={cls}>
      <div className="bubble__time">{time}</div>
      <div className="bubble__text">{props.text}</div>
    </div>
  );
}
