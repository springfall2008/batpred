import assert from 'node:assert/strict'
import { test } from 'node:test'

import { loadTs } from './load-ts.mjs'

const { roundTimeTicks, timeTicks } = loadTs(new URL('../src/utils/chartTicks.ts', import.meta.url))
const at = (text) => Date.parse(text)
const clock = (ticks, timeZone) => Array.from(ticks, (tick) => new Intl.DateTimeFormat('en-GB', { timeZone, hour: '2-digit', minute: '2-digit' }).format(tick))

test('time axis marks land on whole hours for the plan\'s time zone', () => {
  assert.deepEqual(clock(timeTicks(at('2026-12-08T02:26Z'), at('2026-12-09T02:26Z'), 'Europe/London'), 'Europe/London'), ['03:00', '06:00', '09:00', '12:00', '15:00', '18:00', '21:00', '00:00'])
  // Nepal is 5 hours 45 minutes ahead
  assert.deepEqual(clock(timeTicks(at('2026-12-08T02:26Z'), at('2026-12-08T08:26Z'), 'Asia/Kathmandu'), 'Asia/Kathmandu'), ['09:00', '10:00', '11:00', '12:00', '13:00', '14:00'])
})

test('marks stay on whole hours after the clocks change, and get finer when zoomed in', () => {
  assert.deepEqual(clock(timeTicks(at('2026-10-24T12:00Z'), at('2026-10-26T12:00Z'), 'Europe/London'), 'Europe/London'), ['18:00', '00:00', '06:00', '12:00', '18:00', '00:00', '06:00', '12:00'])
  assert.deepEqual(clock(timeTicks(at('2026-12-08T10:02Z'), at('2026-12-08T10:40Z'), 'UTC'), 'UTC'), ['10:05', '10:10', '10:15', '10:20', '10:25', '10:30', '10:35', '10:40'])
})

test('a chart of days is marked at whole days, which do not move when it is panned', () => {
  const days = (from, to, zone = 'UTC') => Array.from(timeTicks(at(from), at(to), zone, 86_400_000), (tick) => new Date(tick).toISOString().slice(0, 10))
  assert.deepEqual(days('2026-12-01', '2026-12-03'), ['2026-12-01', '2026-12-02', '2026-12-03'])
  const month = days('2026-11-01', '2026-12-01')
  assert.ok(month.length > 2 && month.length < 10)
  assert.deepEqual(days('2026-11-03', '2026-12-03').filter((day) => day <= '2026-12-01'), month.filter((day) => day >= '2026-11-03'))
  assert.deepEqual(Array.from(timeTicks(5, 5)), [])
})

test('a narrow chart gets fewer marks, still on whole hours', () => {
  const scale = { min: at('2026-12-08T02:26Z'), max: at('2026-12-09T02:26Z'), width: 300 }
  roundTimeTicks('UTC')(scale)
  assert.deepEqual(clock(scale.ticks.map(({ value }) => value), 'UTC'), ['06:00', '12:00', '18:00', '00:00'])
})

test('a zone 45 minutes off the hour is marked at every zoom', () => {
  for (const minutes of [20, 40, 70, 85, 100, 200, 1440]) {
    assert.ok(timeTicks(at('2026-12-08T10:02Z'), at('2026-12-08T10:02Z') + minutes * 60_000, 'Asia/Kathmandu').length > 2, `${minutes} minutes`)
  }
})
