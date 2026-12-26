import { expect, it } from 'vitest'
import {
  githubInstallation,
  parseConnections,
  providerLoginUrl,
  selectedAccount,
  type Provider,
} from './useConnections'

const personal = {
  id: 'alex',
  label: 'Alex',
  active: true,
  reconnect: false,
  target: { id: 'r', label: 'repo' },
}
const github: Provider = { provider: 'github', configured: true, accounts: [personal] }
const snapshot = {
  revision: 'initial',
  providers: [
    github,
    { provider: 'jira', configured: false, accounts: [] },
    { provider: 'calendar', configured: false, accounts: [] },
  ],
}

it('requires a personal account with an active target for every provider', () => {
  expect(parseConnections(snapshot).revision).toBe('initial')
  expect(selectedAccount(github)).toBe(personal)
  expect(selectedAccount({ ...github, configured: false })).toBeUndefined()
  for (const invalid of [{ active: false }, { reconnect: true }, { target: null }]) {
    expect(selectedAccount({ ...github, accounts: [{ ...personal, ...invalid }] })).toBeUndefined()
  }
})

it('rejects retired shared IDs even when accompanied by a valid target', () => {
  for (const target of [null, personal.target]) {
    const stale = { ...github, accounts: [{ ...personal, id: 'workspace', target }] }
    expect(selectedAccount(stale)).toBeUndefined()
    expect(() =>
      parseConnections({ ...snapshot, providers: [stale, ...snapshot.providers.slice(1)] }),
    ).toThrow(/verify/)
  }
})

it('rejects missing revisions and ambiguous account lists', () => {
  expect(() => parseConnections({ ...snapshot, revision: '' })).toThrow(/verify/)
  expect(() => parseConnections({ ...snapshot, providers: [github, github, github] })).toThrow(/verify/)
  expect(() =>
    parseConnections({
      ...snapshot,
      providers: snapshot.providers.map((item) => ({ ...item, accounts: [personal, personal] })),
    }),
  ).toThrow(/verify/)
})

it('only accepts the expected authorization endpoint for each provider', () => {
  const githubUrl = 'https://github.com/login/oauth/authorize?state=sample'
  const jiraUrl = 'https://auth.atlassian.com/authorize?state=sample'
  const calendarUrl = 'https://accounts.google.com/o/oauth2/v2/auth?state=sample'
  expect(providerLoginUrl('github', githubUrl)).toBe(githubUrl)
  expect(providerLoginUrl('jira', jiraUrl)).toBe(jiraUrl)
  expect(providerLoginUrl('calendar', calendarUrl)).toBe(calendarUrl)
  for (const value of [
    jiraUrl,
    'javascript:void(0)',
    'https://github.com.invalid/login/oauth/authorize',
    'http://github.com/login/oauth/authorize',
    'https://abc@github.com/login/oauth/authorize',
    'https://github.com/login/oauth/authorize#redirect',
    {},
    null,
  ]) {
    expect(() => providerLoginUrl('github', value)).toThrow(/Unexpected/)
  }
})

it('exposes an installation link only for configured GitHub apps with a valid install URL', () => {
  const install_url = 'https://github.com/apps/meeting-assistant/installations/new'
  expect(githubInstallation({ ...github, install_url })).toBe(install_url)
  for (const url of [
    install_url + '?redirect=x',
    install_url.replace('github.com', 'github.com.invalid'),
    install_url.replace('meeting-assistant', '../meeting-assistant'),
    'javascript:void(0)',
    null,
  ]) {
    expect(githubInstallation({ ...github, install_url: url })).toBeUndefined()
  }
  expect(githubInstallation({ ...github, configured: false, install_url })).toBeUndefined()
  expect(githubInstallation({ ...github, provider: 'jira', install_url })).toBeUndefined()
})
