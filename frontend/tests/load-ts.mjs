import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import ts from 'typescript'

const require = createRequire(import.meta.url)

/** Compile TypeScript or TSX source to CommonJS. */
export const compile = source => ts.transpileModule(source, {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText

/** Run TypeScript or TSX source with only the given globals, and return what it exports. */
export function runTs(source, globals = {}) {
  const module = { exports: {} }
  vm.runInNewContext(compile(source), { module, exports: module.exports, ...globals })
  return module.exports
}

/** Load a source module for a test. Its own imports load too, except those whose path ends with a key of mocks. */
export function loadTs(url, { mocks = {}, ...globals } = {}) {
  return runTs(fs.readFileSync(url, 'utf8'), {
    ...globals,
    require(specifier) {
      const mock = Object.keys(mocks).find(key => specifier.endsWith(key))
      if (mock) return mocks[mock]
      if (specifier.endsWith('.css')) return {}
      if (!specifier.startsWith('.')) return require(specifier)
      const path = ['.ts', '.tsx'].map(extension => new URL(specifier + extension, url)).find(candidate => fs.existsSync(candidate))
      return loadTs(path, { mocks, ...globals })
    }
  })
}

/** Every element in a rendered tree. */
export const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]

/** The text a rendered tree shows. */
export const text = node => typeof node === 'string' || typeof node === 'number' ? String(node) : [node?.props?.children].flat(Infinity).map(child => child || child === 0 ? text(child) : '').join('')

/** Hooks with real state and dependency checks, for calling a component as a function. Call begin() before each render and flush() after it. */
export function fakeHooks() {
  const slots = []
  let cursor = 0, pending = []
  const changed = (old, deps) => !old || !deps || deps.some((dep, index) => !Object.is(dep, old.deps[index]))
  const useEffect = (effect, deps) => {
    const index = cursor++
    const old = slots[index]
    if (changed(old, deps)) pending.push(() => { old?.cleanup?.(); slots[index] = { deps, cleanup: effect() } })
  }
  const useMemo = (create, deps) => {
    const index = cursor++
    if (changed(slots[index], deps)) slots[index] = { deps, value: create() }
    return slots[index].value
  }
  return {
    begin() { cursor = 0 },
    flush() { const run = pending; pending = []; run.forEach(effect => effect()) },
    unmount() { slots.forEach(slot => slot?.cleanup?.()) },
    react: {
      useState(initial) {
        const index = cursor++
        if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
        return [slots[index], next => { slots[index] = typeof next === 'function' ? next(slots[index]) : next }]
      },
      useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial } },
      useId: () => `id-${cursor++}`,
      useMemo,
      useCallback: (callback, deps) => useMemo(() => callback, deps),
      useEffect,
      useLayoutEffect: useEffect
    }
  }
}

export const settle = () => new Promise(resolve => setImmediate(resolve))
