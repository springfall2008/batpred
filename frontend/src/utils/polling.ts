/** Run a poll on a timer while the tab is visible, and at once when the tab is shown again. Returns the function that stops it. */
export function pollWhileVisible(poll: () => void, interval: number): () => void {
  const pollIfVisible = () => { if (!document.hidden) poll() }
  const timer = window.setInterval(pollIfVisible, interval)
  document.addEventListener('visibilitychange', pollIfVisible)
  return () => {
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', pollIfVisible)
  }
}
