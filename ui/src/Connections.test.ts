import { expect, it } from 'vitest'
import {
  githubInstallation,
  parseConnections,
  providerLoginUrl,
  selectedAccount,
  type Provider,
} from './useConnections'

const shared = { id: 'workspace', label: 'Project connection', active: true, reconnect: false, target: null }
const github: Provider = { provider: 'github', configured: true, accounts: [shared] }
const snapshot = {
  revision: 'initial',
  providers: [
    github,
    { provider: 'jira', configured: false, accounts: [] },
    { provider: 'calendar', configured: false, accounts: [] },
  ],
}

it('never accepts a workspace default for a member, or ambiguous account lists', () => {
  expect(() => parseConnections(snapshot, false)).toThrow(/verify/)
  expect(parseConnections(snapshot, true).revision).toBe('initial')
  expect(selectedAccount(github)).toBe(shared)
  expect(() => parseConnections({ ...snapshot, revision: '' }, true)).toThrow(/verify/)
  expect(() => parseConnections({ ...snapshot, providers: [github, github, github] }, true)).toThrow(/verify/)
  expect(() =>
    parseConnections(
      { ...snapshot, providers: snapshot.providers.map((item) => ({ ...item, accounts: [shared, shared] })) },
      true,
    ),
  ).toThrow(/verify/)
  expect(selectedAccount({ ...github, accounts: [{ ...shared, id: 'personal' }] })).toBeUndefined()
  expect(
    selectedAccount({
      ...github,
      accounts: [{ ...shared, id: 'personal', reconnect: true, target: { id: 'r', label: 'repo' } }],
    }),
  ).toBeUndefined()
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
