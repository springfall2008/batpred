import { useEffect, useState } from 'react'
import { readThemePreference, resolveTheme, type ResolvedTheme, type ThemePreference } from '../components/theme'

/** The browser's light, dark or auto preference: applies it to the page and keeps it in local storage. */
export function useThemePreference(): [ThemePreference, (theme: ThemePreference) => void, ResolvedTheme] {
  const [theme, setTheme] = useState<ThemePreference>(() => {
    try {
      return readThemePreference(localStorage.getItem('predbat-theme'))
    } catch {
      // Theme preference is non-critical.
      return 'auto'
    }
  })
  const [systemDark, setSystemDark] = useState(() => window.matchMedia('(prefers-color-scheme: dark)').matches)
  const resolvedTheme = resolveTheme(theme, systemDark)

  useEffect(() => {
    const query = window.matchMedia('(prefers-color-scheme: dark)')
    const updateSystemTheme = (event: MediaQueryListEvent) => setSystemDark(event.matches)

    query.addEventListener('change', updateSystemTheme)

    return () => query.removeEventListener('change', updateSystemTheme)
  }, [])

  useEffect(() => {
    document.documentElement.dataset.theme = resolvedTheme
    document.querySelector('meta[name="theme-color"]')?.setAttribute(
      'content',
      resolvedTheme === 'dark' ? '#111827' : '#f3f4f6'
    )

    try {
      localStorage.setItem('predbat-theme', theme)
    } catch {
      // Theme preference is non-critical.
    }
  }, [resolvedTheme, theme])

  return [theme, setTheme, resolvedTheme]
}
