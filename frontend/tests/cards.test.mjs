import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

import { fakeHooks, loadTs, nodes, runTs, settle, text } from './load-ts.mjs'

const source = readFileSync(new URL('../src/utils/cards.ts', import.meta.url), 'utf8')
const { buildGlanceSummaryYaml, buildPlanSummaryYaml, getPlanSummaryEntities } = runTs(source)

test('uses the entity IDs exposed by the running Predbat instance', () => {
  const entities = [
    { id: 'house.status', name: 'Status', group: 'Predbat Entities' },
    { id: 'house.soc_kw_h0', name: 'Current SoC', group: 'Predbat Entities' },
    { id: 'sensor.unrelated', name: 'Unrelated', group: 'Other' }
  ]

  assert.equal(JSON.stringify(getPlanSummaryEntities(entities).map((entity) => entity.id)), '["house.status","house.soc_kw_h0"]')
  assert.match(buildPlanSummaryYaml(entities), /entity: house\.status/)
  assert.doesNotMatch(buildPlanSummaryYaml(entities), /predbat\.status|sensor\.unrelated/)
  assert.match(buildGlanceSummaryYaml(entities), /^type: glance/)
  assert.match(buildGlanceSummaryYaml(entities), /entities:\n  - entity: house\.status/)
})

test('a refused copy says so, and never claims to have copied', async () => {
  for (const [clipboard, command, wanted] of [
    [async () => {}, false, 'Copied'],
    [async () => { throw new Error('blocked') }, true, 'Copied'],
    [async () => { throw new Error('blocked') }, false, 'Your browser blocked copying']
  ]) {
    const hooks = fakeHooks()
    const { default: CardsPage } = loadTs(new URL('../src/pages/CardsPage.tsx', import.meta.url), {
      mocks: { react: hooks.react },
      navigator: { clipboard: { writeText: clipboard } },
      document: { execCommand: () => command },
      window: { setTimeout() {} },
      fetch: async url => ({ ok: true, json: async () => url.endsWith('entities') ? [{ id: 'predbat.status', name: 'Status', group: 'Predbat Entities' }] : {} })
    })
    const render = () => { hooks.begin(); const tree = CardsPage(); hooks.flush(); return tree }
    render()
    await settle()
    nodes(render()).find(node => node.type === 'button').props.onClick()
    await settle()
    const shown = text(render())
    assert.match(shown, new RegExp(wanted))
    assert.equal(/Copied/.test(shown), wanted === 'Copied')
  }
})
