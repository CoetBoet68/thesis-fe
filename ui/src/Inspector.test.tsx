import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import type { Message, Phase } from './api'
import { Inspector } from './Inspector'

const prompt = 'List my pull requests'
const date = '2026-03-08T09:30:00.001234Z'
const message: Message = {
  role: 'assistant',
  content: 'No open pull requests.',
  meta: {
    bert: { intent: 'github_context', latency_seconds: 0.051 },
    mapper: { mapping: { endpoint: '/github/pulls:list' }, ref_date: date },
    api: { endpoint: '/github/pulls:list', status_code: 200 },
    llm: { latency_seconds: 1.254 },
  },
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function show(reply: Message = message, phases: Phase[] = []) {
  render(<Inspector prompt={prompt} message={reply} phases={phases} />)
  return userEvent.setup()
}

async function editMapper() {
  const user = show()
  await user.click(screen.getByRole('button', { name: 'Training' }))
  await user.click(screen.getByRole('button', { name: 'Mapper' }))
  const form = within(screen.getByRole('form', { name: 'mapper training example' }))
  return {
    form,
    user,
    target: form.getByLabelText('Target mapping (JSON)'),
    save: form.getByRole('button', { name: 'Save mapper example' }),
  }
}

it('keeps diagnostics collapsed and uses persisted timings without a live trace', async () => {
  const user = show()
  const toggle = screen.getByRole('button', { name: 'Diagnostics' })
  expect(toggle.getAttribute('aria-expanded')).toBe('false')
  await user.click(toggle)
  expect(screen.getByText('51 ms')).toBeTruthy()
  expect(screen.getByText('1.25 s')).toBeTruthy()
  await user.click(screen.getByText('API · Integration'))
  expect(screen.getByText(/"status_code": 200/)).toBeTruthy()
  await user.click(toggle)
  expect(screen.queryByText('51 ms')).toBeNull()
})

it('shows live request and response data, redacts credentials, and seeds the mapper editor', async () => {
  const user = show({ role: 'assistant', content: 'Ready' }, [
    {
      phase: 'mapper',
      ms: 310,
      request: { intent: 'jira_context', ref_date: date, headers: { authorization: 'DO-NOT-DISPLAY' } },
      response: { output_json: { endpoint: '/jira/issues:search' } },
    },
  ])
  await user.click(screen.getByRole('button', { name: 'Diagnostics' }))
  await user.click(screen.getByText('Mapper · Parameters'))
  expect(screen.getByText('Request')).toBeTruthy()
  expect(screen.getByText('Response')).toBeTruthy()
  expect(screen.queryByText(/DO-NOT-DISPLAY/)).toBeNull()
  await user.click(screen.getByRole('button', { name: 'Training' }))
  await user.click(screen.getByRole('button', { name: 'Mapper' }))
  const form = within(screen.getByRole('form', { name: 'mapper training example' }))
  expect(form.getByDisplayValue('jira_context')).toBeTruthy()
  expect(form.getByDisplayValue(date)).toBeTruthy()
  expect(form.getByDisplayValue(/issues:search/)).toBeTruthy()
})

it('posts only reviewed BERT fields and blocks repeated saves', async () => {
  const post = vi.fn().mockResolvedValue(Response.json({ id: 21 }))
  vi.stubGlobal('fetch', post)
  const user = show()
  await user.click(screen.getByRole('button', { name: 'Training' }))
  const form = within(screen.getByRole('form', { name: 'BERT training example' }))
  const save = form.getByRole('button', { name: 'Save BERT example' })
  const label = form.getByLabelText('Intent label')
  fireEvent.change(label, { target: { value: '  ' } })
  await user.click(save)
  expect(form.getByRole('alert').textContent).toMatch(/intent label/)
  expect(post).not.toHaveBeenCalled()
  fireEvent.change(label, { target: { value: ' jira_context ' } })
  fireEvent.change(form.getByLabelText('Prompt'), { target: { value: 'Find my issues' } })
  await user.dblClick(save)
  expect(await form.findByText('Saved example #21.')).toBeTruthy()
  expect(post).toHaveBeenCalledTimes(1)
  expect(post).toHaveBeenCalledWith(
    '/api/training/bert',
    expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ prompt: 'Find my issues', label: 'jira_context' }),
    }),
  )
})

it('rejects empty or malformed target mappings and impossible reference dates locally', async () => {
  const post = vi.fn()
  vi.stubGlobal('fetch', post)
  const { user, target, save, form } = await editMapper()
  for (const value of ['{}', 'null', '[1]', '{invalid']) {
    fireEvent.change(target, { target: { value } })
    await user.click(save)
    expect(form.getByRole('alert').textContent).toMatch(/nonempty JSON object/)
  }
  fireEvent.change(target, { target: { value: '{"endpoint":"/test"}' } })
  for (const value of ['', '2026-02-30T12:00:00Z', '2026-01-01T12:30:00']) {
    fireEvent.change(form.getByLabelText('Reference date and time'), { target: { value } })
    await user.click(save)
    expect(form.getByRole('alert').textContent).toMatch(/reference date/)
  }
  expect(post).not.toHaveBeenCalled()
})

it('sends an edited object and original date once, retaining the draft on failure', async () => {
  const post = vi.fn().mockResolvedValue(Response.json({ detail: 'Training unavailable.' }, { status: 503 }))
  vi.stubGlobal('fetch', post)
  const { user, target, save, form } = await editMapper()
  const mapping = { endpoint: '/github/pulls:list', state: 'closed' }
  fireEvent.change(target, { target: { value: JSON.stringify(mapping) } })
  await user.click(save)
  expect((await form.findByRole('alert')).textContent).toBe('Training unavailable.')
  expect(post).toHaveBeenCalledTimes(1)
  expect(post.mock.calls[0]![0]).toBe('/api/training/mapper')
  expect(JSON.parse(post.mock.calls[0]![1].body)).toEqual({
    prompt,
    intent: 'github_context',
    ref_date: date,
    target: mapping,
  })
  expect(form.getByDisplayValue(JSON.stringify(mapping))).toBeTruthy()
})
