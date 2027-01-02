import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

const theme = fs.readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const [light, dark] = theme.split(":root[data-theme='dark']")

function rgb(css, token) {
  if (token === 'bg') {
    const mode = css === dark ? 'dark' : 'light'
    return theme.match(new RegExp(`--default-${mode}-bg: #([a-f0-9]{6});`))[1].match(/../g).map(value => parseInt(value, 16) / 255)
  }
  const pattern = new RegExp(`--color-${token}: #([a-f0-9]{6});`)
  const hex = (css.match(pattern) ?? light.match(pattern))[1]
  return hex.match(/../g).map(value => parseInt(value, 16) / 255)
}

function luminance(colour) {
  return colour.map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
    .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0)
}

for (const [name, css] of [['light', light], ['dark', dark]]) {
  test(`${name} focus rings and field boundaries contrast against both surfaces`, () => {
    const tokens = css.replace('--focus-ring:', '--color-focus-ring:')
    for (const token of ['focus-ring', 'field-border']) {
      for (const surface of ['bg', 'surface']) {
        const levels = [luminance(rgb(tokens, token)), luminance(rgb(css, surface))].sort((a, b) => b - a)
        assert.ok((levels[0] + 0.05) / (levels[1] + 0.05) >= 3, `${name} ${token} on ${surface}`)
      }
    }
  })

  test(`${name} muted and energy text remain readable on plain and highlighted rows`, () => {
    for (const token of ['text-muted', 'text-secondary', 'solar-text-tinted', 'charge-text', 'export-text']) {
      for (const surface of ['bg', 'surface']) {
        for (const tint of [0, 0.1, 0.24]) {
          const background = rgb(css, surface).map((value, index) => value * (1 - tint) + rgb(css, 'current')[index] * tint)
          const levels = [luminance(rgb(css, token)), luminance(background)].sort((a, b) => b - a)
          const contrast = (levels[0] + 0.05) / (levels[1] + 0.05)
          assert.ok(contrast >= 4.5, `${name} ${token} on ${surface} with ${tint} tint: ${contrast.toFixed(2)}:1`)
        }
      }
    }
  })

  test(`${name} solar figures are readable on both surfaces`, () => {
    for (const surface of ['bg', 'surface']) {
      const levels = [luminance(rgb(css, 'solar-text')), luminance(rgb(css, surface))].sort((a, b) => b - a)
      assert.ok((levels[0] + 0.05) / (levels[1] + 0.05) >= 4.5, `${name} solar-text on ${surface}`)
    }
  })

  test(`${name} text on the accent colour is readable`, () => {
    const levels = [luminance(rgb(css, 'semantic-contrast')), luminance(rgb(css, 'current'))].sort((a, b) => b - a)
    assert.ok((levels[0] + 0.05) / (levels[1] + 0.05) >= 4.5)
  })

  test(`${name} warning, success and danger text meet normal-text contrast on plain and tinted surfaces`, () => {
    for (const semantic of ['success', 'warning', 'danger']) {
      for (const surface of ['bg', 'surface']) {
        // Includes the comparison badge tint layered over the best-result row.
        for (const tint of [0, 0.1, 0.12, 0.16, 0.2, 1 - (1 - 0.07) * (1 - 0.16)]) {
          const background = rgb(css, surface).map((value, index) => value * (1 - tint) + rgb(css, semantic)[index] * tint)
          const levels = [luminance(rgb(css, `${semantic}-text`)), luminance(background)].sort((a, b) => b - a)
          const contrast = (levels[0] + 0.05) / (levels[1] + 0.05)
          assert.ok(contrast >= 4.5, `${name} ${semantic} on ${surface} with ${tint} tint: ${contrast.toFixed(2)}:1`)
        }
      }
    }
  })
}

test('log panel text is readable on the dark panel in every theme', () => {
  for (const block of [light, theme.slice(theme.indexOf(":root[data-preset='retro'] {"))]) {
    const console = token => luminance(block.match(new RegExp(`--color-console-${token}: #([a-f0-9]{6})`))[1].match(/../g).map(value => parseInt(value, 16) / 255))
    for (const token of ['text', 'muted', 'accent', 'error', 'warning', 'success']) {
      assert.ok((console(token) + 0.05) / (console('bg') + 0.05) >= 4.5, token)
    }
  }
})

test('pages position the shared button and switch but do not restyle them', () => {
  const source = new URL('../src/', import.meta.url)
  for (const file of fs.readdirSync(source, { recursive: true }).filter(name => name.endsWith('.css') && !name.endsWith('controls.css') && name !== 'index.css')) {
    for (const [, selector, body] of fs.readFileSync(new URL(file, source), 'utf8').matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
      if (/\.(button|switch)(?![\w-])/.test(selector)) assert.doesNotMatch(body, /(^|[;\s])(color|background|border|border-radius|font[\w-]*|padding):/, `${file}: ${selector.trim()}`)
    }
  }
})

test('accent buttons use the text colour made for the accent', () => {
  const source = new URL('../src/', import.meta.url)
  for (const file of fs.readdirSync(source, { recursive: true }).filter(name => name.endsWith('.css'))) {
    for (const [rule] of fs.readFileSync(new URL(file, source), 'utf8').matchAll(/\{[^{}]*\}/g)) {
      if (/background: var\(--color-(current|primary|charge)\)/.test(rule)) assert.doesNotMatch(rule, /[{;\s]color: (white|#fff)/, `${file}: ${rule}`)
    }
  }
})

test('forced colours mark what is selected, and a dialog keeps scrolling to itself', () => {
  const read = file => fs.readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8')
  const forced = read('index.css').split('@media (forced-colors: active)')[1]
  for (const selector of ["[aria-pressed='true']", "[aria-current='page']", ':checked']) assert.ok(forced.includes(selector), selector)
  assert.match(forced, /Highlight/)
  assert.match(read('components/Modal.css'), /::backdrop \{[^}]*overscroll-behavior: contain/)
})

test('text on the filled plan cells is readable in every built-in theme, on plain and striped rows', () => {
  const read = path => fs.readFileSync(new URL(path, import.meta.url), 'utf8')
  const css = read('../src/components/PlanTable.css')
  const hex = value => value.match(/[a-f0-9]{2}/gi).map(pair => parseInt(pair, 16) / 255)
  const mix = (top, share, under) => top.map((value, index) => value * share + under[index] * (1 - share))
  const strength = pattern => Number(css.match(pattern)[1]) / 100
  const lightShare = strength(/var\(--plan-cell-strength, (\d+)%\)/)
  const retroLightShare = strength(/\[data-preset='retro'\]\[data-theme='light'\] \.plan-table\.is-cell-colours[^}]*--plan-cell-strength: (\d+)%/)
  const darkShare = strength(/^:root\[data-theme='dark'\] \.plan-table\.is-cell-colours[^}]*--plan-cell-strength: (\d+)%/m)
  const [, darkRed, darkRedStrength] = read('../src/components/PlanTable.tsx').match(/colour === '(#\w{6})' && \{ '--plan-cell-strength': '(\d+)%'/)
  // The lilac for curtailed solar is the one plan colour kept in const.py
  const curtailed = read('../../apps/predbat/const.py').match(/PV_COLOR_CURTAILED = "(#[0-9A-Fa-f]{6})"/)[1]
  const planColours = [...new Set([...read('../../apps/predbat/output.py').match(/"#[0-9A-Fa-f]{6}"/g).map(value => value.slice(1, -1)), curtailed])].filter(value => value !== '#FFFFFF')
  assert.ok(planColours.includes(darkRed))

  const [normalTokens, retroTokens] = theme.split(":root[data-preset='retro'] {")
  const batteryColours = (tokens, mode) => ['low', 'medium', 'high'].map(level => tokens.match(new RegExp(`--default-${mode}-battery-${level}: (#[a-f0-9]{6})`))[1])
  const themeText = tokens => hex(tokens.match(/--default-light-text: (#[a-f0-9]{6})/)[1])
  const retroSurface = mode => hex(theme.match(new RegExp(`\\[data-preset='retro'\\]\\[data-theme='${mode}'\\] \\{\\s*--color-surface: (#[a-f0-9]{6})`))[1])
  const white = [1, 1, 1], black = [0, 0, 0]
  const themes = {
    light: { share: lightShare, text: themeText(normalTokens), stripe: themeText(normalTokens), surface: rgb(light, 'surface'), battery: batteryColours(normalTokens, 'light') },
    dark: { share: darkShare, text: white, stripe: black, surface: rgb(dark, 'surface'), battery: batteryColours(normalTokens, 'dark') },
    'retro light': { share: retroLightShare, text: themeText(retroTokens), stripe: themeText(retroTokens), surface: retroSurface('light'), battery: batteryColours(retroTokens, 'light') },
    'retro dark': { share: darkShare, text: white, stripe: black, surface: retroSurface('dark'), battery: batteryColours(retroTokens, 'dark') }
  }
  const faint = []
  for (const [name, { share, text, stripe, surface, battery }] of Object.entries(themes)) {
    for (const colour of [...planColours, ...battery]) {
      const plain = mix(hex(colour), colour === darkRed ? Number(darkRedStrength) / 100 : share, surface)
      for (const [row, background] of [['plain', plain], ['striped', mix(stripe, 0.05, plain)]]) {
        const levels = [luminance(text), luminance(background)].sort((a, b) => b - a)
        const contrast = (levels[0] + 0.05) / (levels[1] + 0.05)
        if (contrast < 4.5) faint.push(`${name} ${colour} ${row}: ${contrast.toFixed(2)}:1`)
      }
    }
  }
  assert.deepEqual(faint, [])
})

test('text on the filled action cells is readable in every built-in theme, on plain and striped rows', () => {
  const css = fs.readFileSync(new URL('../src/components/PlanTable.css', import.meta.url), 'utf8')
  const block = selector => css.slice(css.indexOf(selector)).match(/\{([^}]*)\}/)[1]
  const shares = text => ['action-strength', 'action-secondary-strength'].map(name => Number(text.match(new RegExp(`--plan-${name}: (\\d+)%`))[1]) / 100)
  const lightShares = shares(block('\n.plan-table.is-filled-actions {'))
  const darkShares = shares(block("\n:root[data-theme='dark'] .plan-table.is-filled-actions {"))
  const hex = value => value.match(/[a-f0-9]{2}/gi).map(pair => parseInt(pair, 16) / 255)
  const mix = (top, share, under) => top.map((value, index) => value * share + under[index] * (1 - share))
  const [normalTokens, retroTokens] = theme.split(":root[data-preset='retro'] {")
  const faint = []
  for (const [preset, tokens] of [['', normalTokens], ['retro ', retroTokens]]) {
    for (const mode of ['light', 'dark']) {
      const colour = name => hex(tokens.match(new RegExp(`--default-${mode}-${name}: (#[a-f0-9]{6})`))[1])
      const surface = preset
        ? hex(theme.match(new RegExp(`\\[data-preset='retro'\\]\\[data-theme='${mode}'\\] \\{\\s*--color-surface: (#[a-f0-9]{6})`))[1])
        : rgb(mode === 'light' ? light : dark, 'surface')
      for (const action of ['charge', 'export']) {
        const [strong, secondary] = mode === 'light' ? lightShares : darkShares
        for (const [kind, share, text] of [['active', strong, [1, 1, 1]], ['hold or freeze', secondary, colour('text')]]) {
          const plain = mix(colour(action), share, surface)
          for (const background of [plain, mix(colour('text'), 0.05, plain)]) {
            const levels = [luminance(text), luminance(background)].sort((a, b) => b - a)
            const contrast = (levels[0] + 0.05) / (levels[1] + 0.05)
            if (contrast < 4.5) faint.push(`${preset}${mode} ${kind} ${action}: ${contrast.toFixed(2)}:1`)
          }
        }
      }
    }
  }
  assert.deepEqual(faint, [])
  // A custom colour can be any lightness, so the browser picks black or white against the same fill
  for (const action of ['charge', 'export']) {
    assert.ok(css.includes(`color: contrast-color(var(--plan-${action}-fill));`), action)
    assert.ok(css.includes(`background-color: var(--plan-${action}-fill);`), action)
  }
})

test('the plan\'s event badges, focus ring and light Retro car text keep enough contrast', () => {
  const css = fs.readFileSync(new URL('../src/components/PlanTable.css', import.meta.url), 'utf8')
  assert.match(css, /\n\.plan-saving-session-badge \{[^}]*\n  color: var\(--color-text\);/)
  // The cell's text colour, which the tests above check against every fill
  assert.match(css, /td\.has-plan-cell-colour \{[^}]*--focus-ring: var\(--plan-cell-text\);/)
  const solarText = css.match(/\.plan-pv-value\.is-generating \{\s*color: var\((--[\w-]+)\)/)[1]
  assert.match(css, new RegExp(`td\\.has-plan-cell-colour \\{[^}]*${solarText}: var\\(--plan-cell-text\\);`))
  const retro = theme.match(/\[data-preset='retro'\]\[data-theme='light'\] \{([^}]*)\}/)[1]
  const colour = name => retro.match(new RegExp(`--color-${name}: #([a-f0-9]{6});`))[1].match(/../g).map(pair => parseInt(pair, 16) / 255)
  const text = theme.split(":root[data-preset='retro'] {")[1].match(/--default-light-text: #([a-f0-9]{6})/)[1].match(/../g).map(pair => parseInt(pair, 16) / 255)
  const striped = colour('surface').map((value, index) => value * 0.95 + text[index] * 0.05)
  assert.ok((luminance(striped) + 0.05) / (luminance(colour('car')) + 0.05) >= 4.5)
})
