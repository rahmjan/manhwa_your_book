import { useState } from 'react'
import { api, type ChapterAction, type Series } from './api'

const ACTIONS: { action: ChapterAction; label: string; confirm: string }[] = [
  { action: 'generate', label: 'Generate', confirm: 'Script and draw these chapters now, even outside the reading window?' },
  { action: 'redraw', label: 'Regenerate panels', confirm: 'Delete the drawn panels and draw them again from the same script?' },
  { action: 'rescript', label: 'Rescript', confirm: 'Delete the script and panels, and have Claude write a new script (uses your subscription)?' },
  { action: 'reletter', label: 'Redo bubbles', confirm: 'Redo only the speech bubbles?' },
  { action: 'delete', label: 'Delete', confirm: 'Delete these chapters completely (text, script, panels)? Chapters inside the reading window are fetched again automatically.' },
]

export default function ChapterList({ series, onChange }: { series: Series; onChange: () => void }) {
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const cur = series.progress.chapter_number
  const numbers = series.chapters.map((c) => c.number)
  const allSelected = numbers.length > 0 && numbers.every((n) => selected.has(n))

  function toggle(n: number) {
    const next = new Set(selected)
    if (next.has(n)) next.delete(n)
    else next.add(n)
    setSelected(next)
  }

  async function run(action: ChapterAction, confirmText: string) {
    const list = [...selected].sort((a, b) => a - b)
    if (!list.length || !window.confirm(`Chapters ${list.join(', ')}: ${confirmText}`)) return
    setBusy(true)
    try {
      const { results } = await api.chapterActions(series.id, list, action)
      const skipped = Object.entries(results).filter(([, r]) => r.startsWith('skipped') || r === 'not found')
      setMessage(skipped.length
        ? `Done. ${skipped.map(([n, r]) => `ch${n}: ${r}`).join('; ')}`
        : `Done: ${action} on ${list.length} chapter(s).`)
      setSelected(new Set())
      onChange()
    } catch (e) {
      setMessage(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="chapter-actions">
        <label>
          <input
            type="checkbox" checked={allSelected}
            onChange={() => setSelected(allSelected ? new Set() : new Set(numbers))}
          /> All
        </label>
        <span className="muted small">{selected.size} selected</span>
        {ACTIONS.map((a) => (
          <button
            key={a.action} disabled={busy || selected.size === 0}
            className={a.action === 'delete' ? 'danger' : ''}
            onClick={() => run(a.action, a.confirm)}
          >{a.label}</button>
        ))}
      </div>
      {message && <p className="small muted">{message}</p>}
      <ul className="chapters">
        {series.chapters.map((c) => (
          <li key={c.number} className={c.number === cur ? 'current' : ''}>
            <input type="checkbox" checked={selected.has(c.number)} onChange={() => toggle(c.number)} />
            <a href={`#/read/${series.id}/${c.number}`}>{c.title || `Chapter ${c.number}`}</a>
            {c.requested && c.status !== 'ready' && <span className="badge queued" title="Requested: generated up to ready">queued</span>}
            <span className={`badge ${c.status}`}>{c.status}</span>
            {c.error && <span className="error small" title={c.error}>error</span>}
          </li>
        ))}
      </ul>
    </>
  )
}
