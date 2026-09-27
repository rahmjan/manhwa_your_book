import { useEffect, useState } from 'react'
import { api, type Theme } from './api'
import StatusBar from './StatusBar'
import { go } from './useHashRoute'
import { usePoll } from './usePoll'

export default function Library() {
  const { data: series, error, refresh } = usePoll(api.listSeries, 5000, () => false, [])
  const [url, setUrl] = useState('')
  const [description, setDescription] = useState('')
  const [themes, setThemes] = useState<Theme[]>([])
  const [theme, setTheme] = useState('default')
  const [busy, setBusy] = useState(false)
  const [addError, setAddError] = useState<string | null>(null)

  useEffect(() => {
    api.themes().then(setThemes).catch((err) => setAddError(String(err)))
  }, [])

  async function add(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setAddError(null)
    try {
      const { id } = await api.addSeries(url.trim(), description.trim(), theme)
      go(`/series/${id}`)
    } catch (err) {
      setAddError(String(err))
    } finally {
      setBusy(false)
    }
  }

  async function rename(id: number, title: string) {
    const name = window.prompt('Rename series', title)?.trim()
    if (!name || name === title) return
    setAddError(null)
    try {
      await api.renameSeries(id, name)
      refresh()
    } catch (err) {
      setAddError(String(err))
    }
  }

  return (
    <main className="page library-page">
      <h1>Manhwa Your Book</h1>
      <div className="workspace">
      <div className="workspace-main">
      <form className="add" onSubmit={add}>
        <div className="add-row">
          <input
            type="url" required placeholder="Paste the novel page or a chapter URL (usually chapter 1)"
            value={url} onChange={(e) => setUrl(e.target.value)}
          />
          <button disabled={busy}>{busy ? 'Fetching…' : 'Add'}</button>
        </div>
        <textarea
          rows={3} placeholder="Description / summary (optional, taken from the novel page if empty). The art style is based on it."
          value={description} onChange={(e) => setDescription(e.target.value)}
        />
        <label className="theme-field">
          Art theme
          <select value={theme} onChange={(e) => setTheme(e.target.value)}>
            {themes.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
          <span className="small muted">{themes.find((t) => t.id === theme)?.description}</span>
        </label>
      </form>
      {addError && <p className="error">{addError}</p>}
      {error && <p className="error">{error}</p>}
      <ul className="library">
        {series?.map((s) => (
          <li key={s.id}>
            <a href={`#/series/${s.id}`}>{s.title}</a>
            <span className="muted">
              {s.has_bible ? `Chapter ${s.chapter}` : 'setting up…'}
            </span>
            <button onClick={() => rename(s.id, s.title)}>Rename</button>
            <a className="button" href={`#/read/${s.id}/${s.chapter}`}>Continue</a>
          </li>
        ))}
      </ul>
      {series?.length === 0 && <p className="muted">No series yet.</p>}
      </div>
      <StatusBar />
      </div>
    </main>
  )
}
