import { useId, useRef, useState, type FormEvent } from 'react'
import { Activity, Check, ChevronDown, Database, Save } from 'lucide-react'
import { trainBert, trainMapper, type RequestScope, type Message, type Phase, type PhaseName } from './api'
import './Inspector.css'

type Props = { scope?: RequestScope; message: Message; prompt: string; phases: Phase[] }
type Model = 'bert' | 'mapper'
type Draft = { prompt: string; intent: string; date: string; target: string }
const stages: [PhaseName, string][] = [
  ['bert', 'BERT · Intent'],
  ['mapper', 'Mapper · Parameters'],
  ['api', 'API · Integration'],
  ['llm', 'LLM · Reply'],
]

function text(...values: unknown[]) {
  return values.find((v): v is string => typeof v === 'string' && v.trim().length > 0) ?? ''
}

function pretty(data: unknown) {
  return JSON.stringify(
    data,
    (key, value) =>
      /^(authorization|cookie|headers?|.*password|.*secret|.*token|api[_-]?key)$/i.test(key)
        ? undefined
        : value,
    2,
  )
}

function Diagnostics({ message, phases }: Pick<Props, 'message' | 'phases'>) {
  const rows = stages.map(([key, title]) => {
    const trace = phases.find((p) => p.phase === key)
    const saved = message.meta?.[key]
    if (!trace && !saved) return null
    const ms = trace?.ms ?? (typeof saved?.latency_seconds === 'number' ? saved.latency_seconds * 1000 : null)
    return (
      <details className="inspect-stage" key={key}>
        <summary>
          <ChevronDown size={14} aria-hidden />
          {title}
          <span>
            {ms === null ? '' : ms >= 1000 ? (ms / 1000).toFixed(2) + ' s' : Math.round(ms) + ' ms'}
          </span>
        </summary>
        {trace ? (
          <>
            <h4>Request</h4>
            <pre>{pretty(trace.request)}</pre>
            <h4>Response</h4>
            <pre>{pretty(trace.response)}</pre>
          </>
        ) : (
          <pre>{pretty(saved)}</pre>
        )}
      </details>
    )
  })
  return (
    <div className="inspect-panel">
      {rows}
      {message.meta?.error != null && <pre>{pretty(message.meta.error)}</pre>}
      {!rows.some(Boolean) && message.meta?.error == null && (
        <p>No diagnostics were recorded for this reply.</p>
      )}
    </div>
  )
}

function defaults({ message, phases, prompt }: Props, model: Model): Draft {
  const bert = phases.find((p) => p.phase === 'bert')
  const mapper = phases.find((p) => p.phase === 'mapper')
  const intent = text(message.meta?.bert?.intent, bert?.response.prediction, mapper?.request.intent)
  const target = message.meta?.mapper?.mapping ?? mapper?.response.output_json
  return {
    prompt: text(prompt, model === 'bert' ? bert?.request.text : mapper?.request.prompt),
    intent: model === 'mapper' ? text(mapper?.request.intent, intent) : intent,
    date: text(message.meta?.mapper?.ref_date, mapper?.request.ref_date, mapper?.response.ref_date),
    target: target ? pretty(target) : '',
  }
}

function validDate(value: string) {
  // Date.parse alone normalizes impossible dates such as February 30.
  if (
    !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:\d\d)$/.test(value) ||
    value.startsWith('0000') ||
    !Number.isFinite(Date.parse(value))
  )
    return false
  const day = value.slice(0, 10)
  return new Date(day + 'T00:00:00Z').toISOString().slice(0, 10) === day
}

function mapping(value: string): Record<string, unknown> {
  let parsed: unknown
  try {
    parsed = JSON.parse(value)
  } catch {
    /* Explain the expected shape below. */
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) || !Object.keys(parsed).length) {
    throw new Error('Enter a nonempty JSON object for the target mapping.')
  }
  return parsed as Record<string, unknown>
}

function TrainingForm({ model, initial, scope }: { model: Model; initial: Draft; scope?: RequestScope }) {
  const [edits, setEdits] = useState<Partial<Draft>>({})
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState('')
  const pending = useRef(false)
  const draft = { ...initial, ...edits }
  const mapper = model === 'mapper'
  const name = mapper ? 'mapper' : 'BERT'

  function edit(field: keyof Draft, value: string) {
    setEdits((previous) => ({ ...previous, [field]: value }))
    setError('')
    setSaved('')
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending.current || saved) return
    const prompt = draft.prompt.trim()
    const intent = draft.intent.trim()
    const ref_date = draft.date.trim()
    pending.current = true
    setError('')
    try {
      if (!prompt || Array.from(prompt).length > 16000)
        throw new Error('Use a prompt of 1 to 16,000 characters.')
      if (!intent || Array.from(intent).length > 255) {
        throw new Error('Use an intent label of 1 to 255 characters.')
      }
      if (mapper && !validDate(ref_date)) {
        throw new Error('Use a valid ISO reference date and time with Z or a UTC offset.')
      }
      const target = mapper ? mapping(draft.target) : null
      setSaving(true)
      const result = target
        ? await trainMapper({ prompt, intent, ref_date, target }, scope)
        : await trainBert({ prompt, label: intent }, scope)
      setSaved(result.id == null ? 'Example saved.' : 'Saved example #' + result.id + '.')
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not save this example.')
    } finally {
      pending.current = false
      setSaving(false)
    }
  }

  return (
    <form className="inspect-form" onSubmit={save} aria-label={name + ' training example'}>
      <fieldset disabled={saving}>
        <label>
          Prompt
          <textarea rows={2} value={draft.prompt} onChange={(e) => edit('prompt', e.target.value)} />
        </label>
        <label>
          {mapper ? 'Intent' : 'Intent label'}
          <input value={draft.intent} onChange={(e) => edit('intent', e.target.value)} />
        </label>
        {mapper && (
          <>
            <label>
              Reference date and time
              <input
                value={draft.date}
                onChange={(e) => edit('date', e.target.value)}
                placeholder="2026-03-08T09:30:00Z"
                spellCheck={false}
              />
            </label>
            <label>
              Target mapping (JSON)
              <textarea
                className="inspect-json"
                value={draft.target}
                rows={6}
                onChange={(e) => edit('target', e.target.value)}
                spellCheck={false}
              />
            </label>
          </>
        )}
        {error && <p role="alert">{error}</p>}
        <div className="inspect-actions">
          <button type="submit" className="primary" disabled={saving || !!saved}>
            {saved ? <Check size={15} aria-hidden /> : <Save size={15} aria-hidden />}
            {saving ? 'Saving…' : 'Save ' + name + ' example'}
          </button>
          <span role="status">{saved}</span>
        </div>
      </fieldset>
    </form>
  )
}

export function Inspector(props: Props) {
  const [section, setSection] = useState<'diagnostics' | 'training' | null>(null)
  const [model, setModel] = useState<Model | null>(null)
  const id = useId()
  const key = props.message.id ?? props.message.created_at ?? props.prompt
  if (props.message.role !== 'assistant') return null
  return (
    <div className="reply-inspector">
      <div className="inspect-actions">
        <button
          type="button"
          aria-expanded={section === 'diagnostics'}
          aria-controls={id + '-diagnostics'}
          onClick={() => setSection(section === 'diagnostics' ? null : 'diagnostics')}
        >
          <Activity size={14} aria-hidden />
          Diagnostics
          <ChevronDown size={13} aria-hidden />
        </button>
        <button
          type="button"
          aria-expanded={section === 'training'}
          aria-controls={id + '-training'}
          onClick={() => {
            setModel(model ?? 'bert')
            setSection(section === 'training' ? null : 'training')
          }}
        >
          <Database size={14} aria-hidden />
          Training
          <ChevronDown size={13} aria-hidden />
        </button>
      </div>
      <div id={id + '-diagnostics'} hidden={section !== 'diagnostics'}>
        {section === 'diagnostics' && <Diagnostics message={props.message} phases={props.phases} />}
      </div>
      <div id={id + '-training'} className="inspect-panel" hidden={section !== 'training'} key={key}>
        <div className="inspect-actions">
          {(['bert', 'mapper'] as const).map((item) => (
            <button
              type="button"
              className="soft"
              key={item}
              aria-pressed={model === item}
              onClick={() => setModel(item)}
            >
              {item === 'bert' ? 'BERT' : 'Mapper'}
            </button>
          ))}
        </div>
        <p>Save a reviewed example for future training. This leaves the running model unchanged.</p>
        {model &&
          (['bert', 'mapper'] as const).map((item) => (
            <div key={item} hidden={model !== item}>
              <TrainingForm scope={props.scope} model={item} initial={defaults(props, item)} />
            </div>
          ))}
      </div>
    </div>
  )
}
