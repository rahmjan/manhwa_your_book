import Library from './Library'
import Reader from './Reader'
import SeriesPage from './SeriesPage'
import { useHashRoute } from './useHashRoute'

export default function App() {
  const [page, a, b] = useHashRoute()
  if (page === 'series' && a) return <SeriesPage id={Number(a)} />
  if (page === 'read' && a && b) return <Reader id={Number(a)} n={Number(b)} />
  return <Library />
}
