import { useEffect, useRef, useState } from 'react'
import { api, type Chapter, type Panel } from './api'
import { go } from './useHashRoute'
import { usePoll } from './usePoll'
import { ImageSlot } from './Versions'

const STEPS = ['pending', 'fetched', 'scripted', 'rendered', 'ready']

export default function Reader({ id, n }: { id: number; n: number }) {
  const { data: ch, error, refresh } = usePoll(
    () => api.chapter(id, n), 4000, (d) => d?.status !== 'ready', [id, n],
  )
  const { data: series } = usePoll(() => api.series(id), 8000, () => true, [id])
  const { data: status } = usePoll(api.status, 4000, () => true, [])
  const [actionError, setActionError] = useState<string | null>(null)
  const restored = useRef(false)

  // Tell the backend where we are (moves the prefetch window) and save scroll.
  useEffect(() => {
    restored.current = false
    window.scrollTo(0, 0)
    api.saveProgress(id, n, 0)
  }, [id, n])

  useEffect(() => {
    let t: number | undefined
    const onScroll = () => {
      clearTimeout(t)
      t = window.setTimeout(() => {
        const max = document.documentElement.scrollHeight - window.innerHeight
        api.saveProgress(id, n, max > 0 ? window.scrollY / max : 0)
      }, 800)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => { window.removeEventListener('scroll', onScroll); clearTimeout(t) }
  }, [id, n])

  // Restore the saved scroll position once the strips have loaded.
  function onStripsLoaded() {
    if (restored.current || !series || series.progress.chapter_number !== n) return
    restored.current = true
    const max = document.documentElement.scrollHeight - window.innerHeight
    window.scrollTo(0, series.progress.scroll * max)
  }

  const ahead = series?.chapters.filter((c) => c.number > n && c.number <= n + 2) ?? []
  const act = (step: 'rescript' | 'redraw' | 'generate') => {
    setActionError(null)
    api.regenerate(id, n, step).then(refresh, (e) => setActionError(String(e)))
  }

  return (
    <div className="reader">
      <header className="reader-bar">
        <div className="reader-bar-inner">
          <a href={`#/series/${id}`}>☰</a>
          <span className="title">{ch?.title ?? `Chapter ${n}`}</span>
          <span className="ahead" title="Next chapters being prepared">
            {ahead.map((c) => <span key={c.number} className={`pip ${c.status}`} title={`Ch ${c.number}: ${c.status}`} />)}
          </span>
        </div>
      </header>

      <div className="reader-layout">
        <main>
          {error && <p className="error page">{error}</p>}
          {ch && <ChapterBody ch={ch} onLoaded={onStripsLoaded} onPanel={(action) => {
            setActionError(null)
            action().then(refresh, (e) => setActionError(String(e)))
          }} id={id} n={n} />}

          {ch && (
            <footer className="reader-foot">
              {n > 1 && <button onClick={() => go(`/read/${id}/${n - 1}`)}>← Previous</button>}
              {ch.has_next && <button className="primary" onClick={() => go(`/read/${id}/${n + 1}`)}>Next chapter →</button>}
            </footer>
          )}
        </main>
        <aside className="generation-sidebar">
          {ch && (
            <section className="statusbar">
              <p className="hint small">
                {ch.status}
                {ch.requested && ch.status !== 'ready' && ' · queued for generation'}
                {!ch.requested && ch.status !== 'ready' && status?.auto_generate === false
                  && ' · automatic generation is off'}
              </p>
              <div className="chapter-card-actions">
                {ch.status !== 'ready' && !ch.requested && status?.auto_generate === false && (
                  <button className="primary" onClick={() => act('generate')}>Generate chapter</button>
                )}
                {ch.status !== 'ready' && ch.script && <button onClick={() => act('rescript')}>Rewrite script</button>}
                {ch.status === 'ready' && <button onClick={() => act('redraw')}>Redraw chapter</button>}
              </div>
              {actionError && <p className="error small">{actionError}</p>}
            </section>
          )}
        </aside>
      </div>
    </div>
  )
}

type View = 'manhwa' | 'panels' | 'script' | 'text'

const STEP_HELP: Record<string, string> = {
  pending: 'waiting to be fetched from the novel site',
  fetched: 'novel text downloaded, no script yet',
  scripted: 'script (panels + dialogue) written, drawing panels',
  rendered: 'all panels drawn, adding speech bubbles',
  ready: 'panels lettered and stitched into the final strips',
}

/** Where a panel happens: its scene's location and lighting (older scripts only have a location). */
function place(ch: Chapter, p: Panel): string {
  const scene = ch.script?.scenes?.find((s) => s.id === p.scene)
  return scene ? `${scene.location} (${scene.lighting})` : p.location ?? '?'
}

function ChapterBody({ ch, id, n, onLoaded, onPanel }: {
  ch: Chapter
  id: number
  n: number
  onLoaded: () => void
  onPanel: (action: () => Promise<unknown>) => void
}) {
  const loaded = useRef(0)
  const [chosen, setChosen] = useState<View | null>(null)
  useEffect(() => setChosen(null), [ch.number])
  const available: Record<View, boolean> = {
    manhwa: ch.status === 'ready',
    panels: ch.panels.some((p) => p.url),
    script: !!ch.script,
    text: !!ch.text,
  }
  const fallback: View = available.manhwa ? 'manhwa' : available.script ? 'script' : 'text'
  const view = chosen && available[chosen] ? chosen : fallback
  const step = STEPS.indexOf(ch.status)
  const total = ch.script?.panels.length ?? 0
  const drawn = ch.panels.filter((p) => p.url).length

  return (
    <>
      <nav className="view-switch">
        {(['manhwa', 'panels', 'script', 'text'] as View[]).map((v) => (
          <button key={v} className={v === view ? 'active' : ''} disabled={!available[v]} onClick={() => setChosen(v)}>
            {{ manhwa: 'Manhwa', panels: `Panels${total ? ` ${drawn}/${total}` : ''}`, script: 'Script', text: 'Chapter text' }[v]}
          </button>
        ))}
      </nav>

      {view === 'manhwa' ? (
        <div className="strips">
          {ch.strips.map((src) => (
            <img key={src} src={src} alt="" onLoad={() => { if (++loaded.current === ch.strips.length) onLoaded() }} />
          ))}
        </div>
      ) : (
        <div className="page">
          {ch.status !== 'ready' && (
            <>
              <div className="progress">
                {STEPS.map((s, i) => <span key={s} className={i <= step ? 'done' : ''} title={STEP_HELP[s]}>{s}</span>)}
              </div>
              <p className="muted small">{STEP_HELP[ch.status] ?? ch.status}</p>
            </>
          )}
          {ch.error && <p className="error small">{ch.error}</p>}
          {view === 'panels' && (
            <div className="panels">
              <p className="muted small">
                Raw drawn panels, before speech bubbles are added. Regenerating or swapping a panel re-letters the chapter.
              </p>
              {ch.panels.map((p, i) => (
                <figure key={i}>
                  <ImageSlot image={p} label={`panel ${i + 1}`} pending={ch.status === 'scripted'} className="panel-slot"
                    onRegenerate={() => onPanel(() => api.regeneratePanel(id, n, i))}
                    onUse={(name) => onPanel(() => api.usePanelVersion(id, n, i, name))}
                    onDelete={(name) => onPanel(() => api.deletePanelVersion(id, n, i, name))} />
                  <figcaption className="muted small">{i + 1}. {ch.script?.panels[i]?.action}</figcaption>
                </figure>
              ))}
            </div>
          )}
          {view === 'script' && ch.script && (
            <>
              {ch.script.summary && <p className="muted">{ch.script.summary}</p>}
              {ch.script.panels.map((p, i) => (
                <div className="storyboard" key={i}>
                  <div className="shot">{i + 1}. {p.shot} @ {place(ch, p)}: {p.action}</div>
                  {(p.cast.length > 0 || !!p.creatures?.length || !!p.entries?.length) && (
                    <div className="cast">
                      {p.cast.map((m) => <span key={m.look} className="chip mono">{m.position}: {m.look}</span>)}
                      {p.creatures?.map((c) => <span key={c.entry} className="chip mono">{c.position}: {c.entry}</span>)}
                      {p.entries?.map((e) => <span key={e} className="chip mono">{e}</span>)}
                    </div>
                  )}
                  {p.bubbles.map((b, j) => (
                    <p key={j} className={`bubble ${b.type}`}>
                      {b.speakers.length > 0 && <b className="mono">{b.speakers.join(' + ')}: </b>}{b.text}
                    </p>
                  ))}
                </div>
              ))}
            </>
          )}
          {view === 'text' && (ch.text
            ? <article className="novel">{ch.text.split('\n\n').map((p, i) => <p key={i}>{p}</p>)}</article>
            : <p className="muted">Fetching chapter…</p>)}
        </div>
      )}
    </>
  )
}
