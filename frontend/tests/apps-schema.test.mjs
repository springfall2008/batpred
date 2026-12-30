import assert from 'node:assert/strict'
import fs from 'node:fs'

import { runTs } from './load-ts.mjs'

const source = fs.readFileSync(new URL('../src/utils/appsSchema.ts', import.meta.url), 'utf8')
const loaded = runTs(source)

const schema = loaded.addEntitySuggestions(
  { $defs: {}, properties: { source: { type: 'string', 'x-ha-entity': true } } },
  [{ id: 'sensor.battery_soc', name: 'Battery state of charge (%)' }]
)

assert.equal(schema.properties.source.anyOf[0].type, 'string')
assert.equal(schema.properties.source.anyOf[1].$ref, '#/$defs/haEntitySuggestion')
assert.equal(schema.$defs.haEntitySuggestion.enum[0], 'sensor.battery_soc')
assert.equal(schema.$defs.haEntitySuggestion.markdownEnumDescriptions[0], 'Battery state of charge (%)')

const listSchema = loaded.addEntitySuggestions(
  {
    $defs: {},
    properties: {
      cars: {
        type: 'array',
        items: { type: ['string', 'number'], 'x-ha-entity': true }
      }
    }
  },
  [{ id: 'sensor.ev_soc', name: 'EV state of charge (%)' }]
)

assert.deepEqual(Array.from(listSchema.properties.cars.items.anyOf[0].type), ['string', 'number'])
assert.equal(listSchema.properties.cars.items.anyOf[1].$ref, '#/$defs/haEntitySuggestion')
