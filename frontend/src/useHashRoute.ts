import { useEffect, useState } from 'react'

/** Tiny hash router: #/, #/series/1, #/read/1/3 */
export function useHashRoute(): string[] {
  const parse = () => window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  const [parts, setParts] = useState(parse)
  useEffect(() => {
    const onChange = () => setParts(parse())
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return parts
}

export const go = (path: string) => { window.location.hash = path }
