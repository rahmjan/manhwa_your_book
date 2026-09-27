import { useCallback, useEffect, useState } from 'react'

/** Load data and refresh it every `ms` while `active` is true. */
export function usePoll<T>(load: () => Promise<T>, ms: number, active: (data: T | null) => boolean, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const refresh = useCallback(() => load().then((d) => { setData(d); setError(null) }, (e) => setError(String(e))), deps)

  useEffect(() => {
    setData(null)
    refresh()
  }, [refresh])

  // Only restart the timer when polling turns on/off: restarting it on every render would
  // postpone it forever whenever something else re-renders the component more often than `ms`.
  const on = active(data)
  useEffect(() => {
    if (!on) return
    const t = setInterval(refresh, ms)
    return () => clearInterval(t)
  }, [on, refresh, ms])
  return { data, error, refresh }
}
