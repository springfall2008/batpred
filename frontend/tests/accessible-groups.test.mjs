import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

test('a labelled div or span has a role, or screen readers may skip its label', () => {
  const source = new URL('../src/', import.meta.url)
  for (const file of fs.readdirSync(source, { recursive: true }).filter(name => name.endsWith('.tsx'))) {
    for (const [tag] of fs.readFileSync(new URL(file, source), 'utf8').matchAll(/<(?:div|span)\s(?:[^>]|=>)*?aria-label=(?:[^>]|=>)*>/g)) {
      assert.match(tag, /\brole=/, `${file}: ${tag}`)
    }
  }
})
