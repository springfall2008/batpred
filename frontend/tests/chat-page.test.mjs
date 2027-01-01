import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const load = (path, globals) => loadTs(new URL(`../src/${path}`, import.meta.url), { URL, URLSearchParams, Error, Promise, JSON, ...globals })
const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body })

/** useChat with a stand-in for Predbat: `answers` maps a chat path to its reply. */
function chatHook(answers, stored) {
  const hooks = fakeHooks()
  const streams = [], sent = [], timers = []
  class EventSource {
    handlers = {}
    constructor(url) { this.url = url; streams.push(this) }
    addEventListener(type, handler) { this.handlers[type] = handler }
    close() { this.closed = true }
    emit(type, data, lastEventId = '') { this.handlers[type]({ data: data && JSON.stringify(data), lastEventId }) }
  }
  const { useChat: runChat } = load('hooks/useChat.ts', {
    EventSource,
    localStorage: { getItem: () => stored, setItem() {}, removeItem() {} },
    window: { setTimeout: callback => timers.push(callback), clearTimeout() {}, setInterval() {}, clearInterval() {} },
    fetch: async (url, options) => {
      const path = url.replace('../chat/', '').split('?')[0]
      const body = options.body && JSON.parse(options.body)
      if (body) sent.push({ path, ...body })
      return answers[path](body)
    },
    mocks: { react: hooks.react }
  })
  const onReconnect = () => {}
  const render = () => { hooks.begin(); const chat = runChat(onReconnect); hooks.flush(); return chat }
  return { render, streams, sent, timers }
}

const history = (id, cursor) => reply({ id, model: null, use_system_context: true, messages: [], cursor })
const conversations = body => reply(body ? { id: 'new' } : { conversations: [], active: null })

test('Chat: a lost connection carries on from the last event seen, so a reply is shown once', async () => {
  const { render, streams, timers } = chatHook({ conversations, history: () => history('one', 5) }, 'one')
  render()
  await settle()
  assert.match(streams[0].url, /conversation=one&cursor=5$/)
  streams[0].emit('open')
  streams[0].emit('delta', { text: 'Hello' }, '6')
  streams[0].emit('error')
  assert.ok(streams[0].closed, 'the browser must not retry the old address, which replays every event')
  timers.at(-1)()
  assert.match(streams[1].url, /cursor=6$/)
  streams[1].emit('delta', { text: ' there' }, '7')
  streams[1].emit('assistant', { text: 'Hello there' }, '8')
  assert.equal(render().entries.map(({ text }) => text).join('|'), 'Hello there')
})

test('Chat: a message to a conversation Predbat has lost is sent once more, to a new one', async () => {
  const { render, sent } = chatHook({
    conversations,
    history: () => history('any', 0),
    send: ({ conversation }) => conversation === 'old' ? reply({ error: 'Unknown conversation' }, 404) : reply({})
  }, 'old')
  render()
  await settle()
  assert.equal(await render().send('Hi'), true)
  assert.deepEqual(sent.filter(({ path }) => path === 'send').map(({ conversation }) => conversation), ['old', 'new'])
  assert.equal(render().entries.map(({ text }) => text).join('|'), 'Hi')
})

test('Chat: a message refused while another reply runs is taken back, and says which chat is busy', async () => {
  const { render } = chatHook({ conversations, history: () => history('one', 0), send: () => reply({ error: 'busy', conversation_id: 'two', turn_id: 't' }, 409) }, 'one')
  render()
  await settle()
  assert.equal(await render().send('Hi'), false)
  const chat = render()
  assert.equal(chat.entries.length, 0)
  assert.equal(chat.busy.conversation, 'two')
  assert.equal(chat.answer, render().answer, 'a new function each render would draw every message again')
})

test('Chat: a list of chats asked for before a reply began does not hide that reply', async () => {
  let answerLate, late = false
  const { render, streams } = chatHook({ conversations: () => late ? new Promise(resolve => { answerLate = () => resolve(conversations()) }) : conversations(), history: () => history('one', 0) }, 'one')
  render()
  await settle()
  late = true
  const refreshed = render().refresh()
  streams[0].emit('busy', { conversation_id: 'one', turn_id: 't' })
  answerLate()
  await refreshed
  assert.equal(render().busy?.turn, 't')
})

test('Chat settings: a provider can be added, and never takes the key of a removed one', async () => {
  const saves = []
  let hooks = fakeHooks()
  const react = Object.fromEntries(Object.keys(hooks.react).map(name => [name, (...args) => hooks.react[name](...args)]))
  const { default: ChatSettings } = load('components/ChatSettings.tsx', {
    fetch: async (url, options) => { if (options.body) saves.push(JSON.parse(options.body)); return reply({ switches: {} }) },
    mocks: { react }
  })
  const type = { type: 'openrouter', url: 'https://openrouter.ai/api/v1', model: 'a/model', needs_key: true, note: '' }
  const settings = { providers: [{ ...type, name: 'openrouter', has_key: true, active: true }], types: [type], ready: true }
  const page = hooks
  const render = () => { hooks = page; hooks.begin(); const tree = ChatSettings({ settings, onSaved() {}, onClose() {} }); hooks.flush(); return nodes(tree) }
  const press = label => render().find(node => node.type === 'button' && (node.props['aria-label'] ?? node.props.children) === label).props.onClick()
  const addProvider = () => {
    press('Add provider')
    const form = render().find(node => node.type.name === 'ProviderForm')
    hooks = fakeHooks()
    hooks.begin()
    nodes(form.type(form.props)).find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
  }
  addProvider()
  assert.ok(render().some(node => node.props?.['aria-label'] === 'Edit openrouter-2'))
  press('Remove openrouter-2')
  press('Remove openrouter')
  addProvider()
  const save = render()[0].props.footer
  nodes(save).filter(node => node.type === 'button').at(-1).props.onClick()
  await settle()
  const [{ name, api_key, original_name }] = saves[0].providers
  assert.deepEqual({ name, api_key, original_name }, { name: 'openrouter', api_key: '', original_name: '' })
})

test('Chat: a model Predbat did not take goes back to the one in use', async () => {
  const { render } = chatHook({ conversations, history: () => reply({ id: 'one', model: 'old/model', use_system_context: true, messages: [], cursor: 0 }), model: () => reply({ error: 'restarting' }, 503) }, 'one')
  render()
  await settle()
  assert.equal(await render().chooseModel('new/model'), false)
  assert.equal(render().model, 'old/model')
  assert.match(render().error, /Unable to change the model/)
})

/** The What If page, asking `answer` for each address it fetches. */
function whatIf(search, answer) {
  const hooks = fakeHooks()
  const { default: AnnualPage } = load('pages/AnnualPage.tsx', {
    window: { location: { search }, addEventListener() {}, setTimeout() {}, clearTimeout() {} },
    fetch: async url => answer(url),
    mocks: { react: hooks.react, '/AnnualForm': {}, '/AnnualResults': {}, '/AnnualCompare': {} }
  })
  return () => { hooks.begin(); const tree = AnnualPage(); hooks.flush(); return tree }
}

test('What If: the tabs keep the run being looked at', () => {
  const render = whatIf('?tab=results&run=older', () => new Promise(() => {}))
  assert.deepEqual(nodes(render()).filter(node => node.type === 'a').map(node => node.props.href), ['?tab=configure&run=older', '?tab=results&run=older', '?tab=compare&run=older'])
})

test('What If: runs that fail to load can be asked for again, even once the settings have loaded', async () => {
  let broken = true
  const setup = { config: {}, octopus: {}, selected: {}, default_costs: {} }
  const render = whatIf('?tab=compare', url => url.endsWith('annual_runs') ? broken ? reply({}, 500) : reply({ runs: [] }) : reply(url.endsWith('annual') ? setup : { state: 'idle' }))
  render()
  await settle()
  assert.match(text(render()), /Unable to load the stored runs: HTTP 500 Retry/)
  assert.doesNotMatch(text(render()), /Loading runs/)
  broken = false
  nodes(render()).find(node => node.type === 'button' && text(node) === 'Retry').props.onClick()
  await settle()
  assert.doesNotMatch(text(render()), /Unable to load|Loading runs/)
})
