import { useEffect, useState, type ReactNode } from 'react'
import { api, ENTRY_CATEGORIES, hasPicture, type Theme, type Bible, type Character, type Entry, type EntryCategory, type Look, type RefPart } from './api'
import ChapterList from './ChapterList'
import StatusBar, { modelLabel } from './StatusBar'
import { go } from './useHashRoute'
import { usePoll } from './usePoll'
import { DescriptionHistory, ImageSlot } from './Versions'

type BibleTab = 'characters' | 'locations' | EntryCategory
/** Tab label, one entry's name, how its picture is drawn (see ENTRY_SHEET in pipeline.py), and kind examples. */
const CATEGORY: Record<EntryCategory, { label: string; one: string; sheet: string; kinds?: string }> = {
  items: { label: 'Items', one: 'item', sheet: 'ref-set' },
  abilities: { label: 'Abilities', one: 'ability', sheet: 'ref-set', kinds: 'magic, skill, technique, bloodline' },
  factions: { label: 'Factions', one: 'faction', sheet: 'ref-body' },
  races: { label: 'Races', one: 'race', sheet: 'ref-body' },
  monsters: { label: 'Monsters', one: 'monster', sheet: 'entry-object' },
  animals: { label: 'Animals', one: 'animal', sheet: 'entry-object' },
  materials: { label: 'Materials', one: 'material', sheet: 'ref-set' },
  others: { label: 'Others', one: 'other entry', sheet: 'ref-set', kinds: 'system window, seal, curse' },
}
const ids = (text: string) => text.split(',').map((t) => t.trim()).filter(Boolean)

/** Ids of bible entries become part of panel scripts: keep them to [a-z0-9_] like the model's. */
function slug(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '')
}

export default function SeriesPage({ id }: { id: number }) {
  const { data: s, error, refresh } = usePoll(() => api.series(id), 5000, () => true, [id])
  const { data: status, refresh: refreshStatus } = usePoll(api.status, 2000, () => true, [])
  const [editing, setEditing] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Form editing: a working copy of the bible plus which block ('style', a character id, or
  // '<category>#<index>' for an entry, which may be new and not have its id yet) is open.
  const [draft, setDraft] = useState<Bible | null>(null)
  const [editTarget, setEditTarget] = useState<string | null>(null)
  const [tab, setTab] = useState<BibleTab>('characters')
  const [themes, setThemes] = useState<Theme[]>([])
  useEffect(() => { api.themes().then(setThemes).catch(() => {}) }, [])

  if (error) return <main className="page"><p className="error">{error}</p></main>
  if (!s) return <main className="page"><p className="muted">Loading…</p></main>

  async function saveBible() {
    try {
      await api.saveBible(id, JSON.parse(editing!) as Bible)
      setEditing(null)
      setSaveError(null)
      refresh()
    } catch (e) {
      setSaveError(String(e))
    }
  }

  function startEdit(target: string) {
    setDraft(structuredClone(s!.bible!))
    setEditTarget(target)
    setSaveError(null)
  }

  function cancelEdit() {
    setDraft(null)
    setEditTarget(null)
    setSaveError(null)
  }

  async function saveDraft() {
    const bible: Bible = { ...draft! }
    for (const c of ENTRY_CATEGORIES) {
      if (bible[c]) bible[c] = bible[c].map((e) => ({ ...e, id: slug(e.id || e.name) }))
    }
    const all = ENTRY_CATEGORIES.flatMap((c) => bible[c] ?? []).map((e) => e.id)
    if (all.some((eid) => !eid)) return setSaveError('Every entry needs a name.')
    if (new Set(all).size !== all.length) return setSaveError('Two entries have the same id.')
    try {
      await api.saveBible(id, bible)
      cancelEdit()
      refresh()
    } catch (e) {
      setSaveError(String(e))
    }
  }

  function updateCharacter(cid: string, patch: (c: Character) => Character) {
    setDraft((d) => d && { ...d, characters: d.characters.map((c) => (c.id === cid ? patch(c) : c)) })
  }

  function updateEntry(category: EntryCategory, index: number, patch: Partial<Entry>) {
    setDraft((d) => d && { ...d, [category]: (d[category] ?? []).map((e, i) => (i === index ? { ...e, ...patch } : e)) })
  }

  function addEntry(category: EntryCategory) {
    const bible = structuredClone(s!.bible!)
    const list = bible[category] ?? []
    const entry: Entry = { id: '', name: '', description: '', owner: null, tags: '', parts: [], first_chapter: s!.progress.chapter_number }
    setDraft({ ...bible, [category]: [...list, entry] })
    setEditTarget(`${category}#${list.length}`)
    setSaveError(null)
  }

  function removeEntry(category: EntryCategory, index: number) {
    const bible = s!.bible!
    cancelEdit()
    act(() => api.saveBible(id, { ...bible, [category]: (bible[category] ?? []).filter((_, i) => i !== index) }))
  }

  const formActions = (
    <div className="form-actions">
      {saveError && <p className="error">{saveError}</p>}
      <button className="primary" onClick={saveDraft}>Save</button>
      <button onClick={cancelEdit}>Cancel</button>
    </div>
  )

  async function regenerateBible() {
    if (s?.bible && !window.confirm('Regenerate the series bible? This will discard all chapter scripts and drawn images so they can be rebuilt with the new bible.')) return
    setBusy(true)
    setActionError(null)
    try {
      await api.regenerateBible(id)
      refresh()
      refreshStatus()
    } catch (e) {
      setActionError(String(e))
    } finally {
      setBusy(false)
    }
  }

  function act(action: () => Promise<unknown>) {
    setActionError(null)
    action().then(refresh, (e) => setActionError(String(e)))
  }

  const history = (key: string, render: (v: Record<string, unknown>) => ReactNode) => (
    <DescriptionHistory entries={s.history[key]} render={render}
      onUse={(i) => act(() => api.useBibleVersion(id, key, i))}
      onDelete={(i) => act(() => api.deleteBibleVersion(id, key, i))} />
  )

  const b = s.bible
  const entryNames = new Map(ENTRY_CATEGORIES.flatMap((c) => (b?.[c] ?? []).map((e) => [e.id, e.name] as const)))
  const ownerNames = new Map([...(b?.characters ?? []).map((c) => [c.id, c.name] as const), ...(b?.factions ?? []).map((f) => [f.id, f.name] as const)])
  const nameList = (list?: string[]) => (list ?? []).map((e) => entryNames.get(e) ?? e).join(', ')
  const cur = s.progress.chapter_number
  const drawingStopped = status?.paused.gpu ? ' (drawing is stopped)' : ''
  return (
    <main className="page wide series-page">
      <p><a href="#/">← Library</a></p>
      <div className="series-heading">
        <h1>{s.title}</h1>
        <button onClick={() => {
          const name = window.prompt('Rename series', s.title)?.trim()
          if (name && name !== s.title) act(() => api.renameSeries(id, name))
        }}>Rename</button>
      </div>
      {themes.length > 0 && (
        <label className="theme-field" title="Panels and location sheets drawn from now on use it, and the next bible and scripts are written for it. Already drawn pictures keep their look until you redraw them.">
          Art theme
          <select value={s.theme} onChange={(e) => act(() => api.setTheme(id, e.target.value))}>
            {themes.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
          <span className="small muted">{themes.find((t) => t.id === s.theme)?.description}</span>
        </label>
      )}
      <div className="workspace">
      <div className="workspace-main">
      <a className="button primary" href={`#/read/${id}/${cur}`}>Read chapter {cur}</a>

      <div className="columns">
      <section className="column chapters-column">
      <h2>Chapters</h2>
      <ChapterList series={s} onChange={refresh} />


      <h2>Danger zone</h2>
      <button className="danger" onClick={async () => {
        if (!window.confirm(`Delete "${s.title}" with all chapters, scripts, characters and images?`)) return
        await api.deleteSeries(id)
        go('/')
      }}>Delete series</button>
      </section>

      <section className="column bible-column">
      <h2>Series bible</h2>
      <div className="bible-actions">
        <button disabled={busy} onClick={regenerateBible}>Regenerate bible</button>
        {b && editing === null && (
          <button onClick={() => { cancelEdit(); setEditing(JSON.stringify(b, null, 2)) }}>Edit bible (JSON)</button>
        )}
        {b && (
          <>
            <button title="Draw every entry picture, character and location sheet that doesn't exist yet, smallest pieces first"
              onClick={() => act(() => api.drawRefs(id, false))}>Draw missing pictures</button>
            <button title="Draw all entry pictures, character and location sheets again; the current ones are kept as earlier versions"
              onClick={() => {
                if (window.confirm('Redraw all entry pictures, character and location sheets? The current ones are kept as earlier versions.')) {
                  act(() => api.drawRefs(id, true))
                }
              }}>Redraw all pictures</button>
          </>
        )}
      </div>
      {actionError && <p className="error">{actionError}</p>}
      {s.description && (
        <details>
          <summary>Description (basis for the art style)</summary>
          <p className="description">{s.description}</p>
        </details>
      )}
      {!b && (
        <p className="muted">
          {modelLabel(s.text_model)} designs the style and characters from the description and the first {s.bible_chapters} chapters
          ({s.chapters.filter((c) => c.number <= s.bible_chapters && c.status !== 'pending').length}/{s.bible_chapters} fetched)…
          {status?.paused.claude && ' Text generation is stopped.'}
        </p>
      )}
      {b && !editing && (
        <>
          {editTarget === 'style' && draft ? (
            <div className="edit-form">
              <Field label="Synopsis" value={draft.synopsis ?? ''} rows={3}
                onChange={(v) => setDraft({ ...draft, synopsis: v })} />
              <Field label="Style description" value={draft.style.description} rows={3}
                onChange={(v) => setDraft({ ...draft, style: { ...draft.style, description: v } })} />
              <Field label="Positive prefix (tags)" mono value={draft.style.positive_prefix} rows={3}
                onChange={(v) => setDraft({ ...draft, style: { ...draft.style, positive_prefix: v } })} />
              <Field label="World setting (tags)" mono value={draft.style.setting_tags ?? ''} rows={2}
                onChange={(v) => setDraft({ ...draft, style: { ...draft.style, setting_tags: v } })} />
              <Field label="Not in this world (negative tags)" mono value={draft.style.setting_negative ?? ''} rows={2}
                onChange={(v) => setDraft({ ...draft, style: { ...draft.style, setting_negative: v } })} />
              <Field label="Negative (tags)" mono value={draft.style.negative} rows={3}
                onChange={(v) => setDraft({ ...draft, style: { ...draft.style, negative: v } })} />
              <Field label="Palette" value={draft.style.palette ?? ''}
                onChange={(v) => setDraft({ ...draft, style: { ...draft.style, palette: v } })} />
              <p className="muted small">Style changes apply to newly drawn images; redraw character sheets and chapters to update existing ones.</p>
              {formActions}
            </div>
          ) : (
            <div className="editable">
              {b.synopsis && <p>{b.synopsis}</p>}
              <p><b>Style:</b> {b.style.description}</p>
              <p className="mono small">{b.style.positive_prefix}</p>
              {b.style.setting_tags && <p className="mono small"><b>World:</b> {b.style.setting_tags}</p>}
              {b.style.setting_negative && <p className="mono small muted"><b>Not in this world:</b> {b.style.setting_negative}</p>}
              {b.style.negative && <p className="mono small muted"><b>Negative:</b> {b.style.negative}</p>}
              {b.style.palette && <p className="small"><b>Palette:</b> {b.style.palette}</p>}
              {editTarget === null && <button className="edit-button" onClick={() => startEdit('style')}>Edit style</button>}
              {history('style', (v) => {
                const st = v.style as Bible['style']
                return <><p>{st.description}</p><p className="mono muted">{st.positive_prefix}</p></>
              })}
            </div>
          )}
          <nav className="view-switch bible-tabs">
            {([['characters', 'Characters', b.characters.length], ['locations', 'Locations', b.locations.length],
              ...ENTRY_CATEGORIES.map((c) => [c, CATEGORY[c].label, b[c]?.length ?? 0])] as [BibleTab, string, number][]).map(([k, label, n]) => (
              <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{label} {n}</button>
            ))}
          </nav>
          {tab === 'characters' && b.characters.map((c) => editTarget === c.id && draft ? (
              <CharacterForm key={c.id} character={draft.characters.find((d) => d.id === c.id)!}
                onChange={(patch) => updateCharacter(c.id, patch)} actions={formActions} />
            ) : (
              <section className="character" key={c.id}>
                <div className="character-heading">
                  <h3>{c.name} <span className="muted small">{c.id} · {c.role}</span></h3>
                  {editTarget === null && <button className="edit-button" onClick={() => startEdit(c.id)}>Edit</button>}
                </div>
                {c.personality && <p className="small muted">{c.personality}</p>}
                {history(`character:${c.id}`, (v) => (
                  <p>{String(v.name)} · {String(v.role)}{v.personality ? ` · ${String(v.personality)}` : ''}</p>
                ))}
                <div className="looks">
                  {c.looks.map((lk) => {
                    const ref = s.refs[lk.id] ?? { face: { url: null, versions: [] }, body: { url: null, versions: [] } }
                    const from = lk.first_chapter ?? c.first_chapter ?? 1
                    const queued = s.look_requests.includes(lk.id)
                    const drawing = s.ref_requests.includes(lk.id)
                    const slot = (part: RefPart) => (
                      <ImageSlot image={ref[part]} label={`${part} sheet`} className={`ref-${part}`} pending={drawing}
                        pendingText={`queued${drawingStopped}`}
                        onRegenerate={() => act(() => api.drawLookRefs(id, lk.id, part, true))}
                        onUse={(name) => act(() => api.useRefVersion(id, lk.id, part, name))}
                        onDelete={(name) => act(() => api.deleteRefVersion(id, lk.id, part, name))} />
                    )
                    return (
                      <div className="look" key={lk.id}>
                        <div className="look-images">
                          {slot('face')}
                          {slot('body')}
                        </div>
                        <b className="mono">{lk.id}</b>
                        {lk.based_on && <span className="muted small"> ← {lk.based_on}</span>}
                        <p className="small muted">{lk.reason}{lk.first_chapter ? ` · from ch${lk.first_chapter}` : ''}</p>
                        <p className="small">{lk.appearance_tags}</p>
                        <p className="small muted">{lk.outfit_tags}</p>
                      {!!lk.entries?.length && <p className="small">Shows: {nameList(lk.entries)}</p>}
                        {history(`look:${lk.id}`, (v) => (
                          <><p>{String(v.appearance_tags)}</p><p className="muted">{String(v.outfit_tags)}</p></>
                        ))}
                        <div className="look-actions">
                          {(ref.face.url || ref.body.url) && (
                            <button title="Draw the face and body sheets again; the current ones are kept as earlier versions"
                              onClick={() => act(() => api.drawLookRefs(id, lk.id, 'all', true))}>Regenerate face + body</button>
                          )}
                          {queued
                            ? <p className="small warn">Redesigning from ch{from}…{status?.paused.claude && ' (text generation is stopped)'}</p>
                            : (
                              <button title={`${modelLabel(s.text_model)} rewrites this look's tags from chapter ${from}, then its face and body are redrawn`}
                                onClick={() => {
                                  if (window.confirm(`Redesign ${lk.id} from chapter ${from}? Its tags are rewritten and its face + body redrawn (the current ones are kept as earlier versions). Already drawn chapters keep the old look until you redraw them.`)) {
                                    act(() => api.regenerateLook(id, lk.id))
                                  }
                                }}>Redesign from ch{from}</button>
                            )}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </section>
            ))}
          {tab === 'locations' && b.locations.map((loc) => (
              <section className="character" key={loc.id}>
                <h3>{loc.name} <span className="muted small">{loc.id}{loc.other_setting ? ' · other setting' : ''}</span></h3>
                <p className="small">{loc.tags}</p>
              {!!loc.entries?.length && <p className="small">Shows: {nameList(loc.entries)}</p>}
                <div className="looks">
                  {(loc.lightings ?? []).map((lt) => {
                    const key = `${loc.id}/${lt.id}`
                    return (
                      <div className="look" key={key}>
                        <div className="look-images">
                          <ImageSlot image={s.sets[key] ?? { url: null, versions: [] }} label={lt.id} className="ref-set"
                            pending={s.set_requests.includes(key)} pendingText={`queued${drawingStopped}`}
                            onRegenerate={() => act(() => api.drawSet(id, loc.id, lt.id))}
                            onUse={(name) => act(() => api.useSetVersion(id, loc.id, lt.id, name))}
                            onDelete={(name) => act(() => api.deleteSetVersion(id, loc.id, lt.id, name))} />
                        </div>
                        <b className="mono">{lt.id}</b>
                        <p className="small muted">{lt.tags}</p>
                        <button className="small" disabled={s.set_requests.includes(key)}
                          title="Draw again the panels set here, e.g. after regenerating this sheet (current panels are kept as versions)"
                          onClick={() => act(() => api.redrawSetPanels(id, loc.id, lt.id))}>Redraw panels here</button>
                      </div>
                    )
                  })}
                </div>
              </section>
            ))}
          {tab !== 'characters' && tab !== 'locations' && (() => {
            const category = tab
            const saved = b[category] ?? []
            const editing = editTarget?.startsWith(`${category}#`) && draft
            const list = editing ? draft[category] ?? [] : saved
            return (
              <>
                {list.map((e, i) => editTarget === `${category}#${i}` && draft ? (
                  <EntryForm key={i} category={category} entry={e} isNew={i >= saved.length} bible={draft}
                    onChange={(patch) => updateEntry(category, i, patch)}
                    onDelete={() => removeEntry(category, i)} actions={formActions} />
                ) : saved[i] && (
                  <section className="character" key={saved[i].id}>
                    <div className="character-heading">
                      <h3>{e.name} <span className="muted small">
                        {[e.id, e.kind, e.first_chapter && `from ch${e.first_chapter}`].filter(Boolean).join(' · ')}
                      </span></h3>
                      {editTarget === null && <button className="edit-button" onClick={() => startEdit(`${category}#${i}`)}>Edit</button>}
                    </div>
                    {e.owner && <p className="small">Belongs to {ownerNames.get(e.owner) ?? e.owner}</p>}
                    {e.description && <p className="small muted">{e.description}</p>}
                    <div className="looks">
                      <div className="look">
                        {hasPicture(category, e) ? (
                          <div className="look-images">
                            <ImageSlot image={s.entries[e.id] ?? { url: null, versions: [] }} label={CATEGORY[category].one}
                              className={CATEGORY[category].sheet} pending={s.entry_requests.includes(e.id)}
                              pendingText={`queued${drawingStopped}`}
                              onRegenerate={() => act(() => api.drawEntry(id, e.id))}
                              onUse={(name) => act(() => api.useEntryVersion(id, e.id, name))}
                              onDelete={(name) => act(() => api.deleteEntryVersion(id, e.id, name))} />
                          </div>
                        ) : (
                          <p className="small muted">No picture of its own: panels that show it draw it from its tags.</p>
                        )}
                        {!!e.parts?.length && <p className="small">Made of: {nameList(e.parts)}</p>}
                        <p className="small mono">{e.tags}</p>
                      </div>
                    </div>
                    {history(`${category}:${e.id}`, (v) => <><p>{String(v.name)}</p><p className="mono muted">{String(v.tags)}</p></>)}
                  </section>
                ))}
                {saved.length === 0 && !editing && (
                  <p className="muted small">No {CATEGORY[category].label.toLowerCase()} in the bible yet. Scripts add them when they first appear.</p>
                )}
                {editTarget === null && <button onClick={() => addEntry(category)}>Add {CATEGORY[category].one}</button>}
              </>
            )
          })()}
        </>
      )}
      {editing !== null && (
        <div className="editor">
          <textarea value={editing} onChange={(e) => setEditing(e.target.value)} rows={30} />
          {saveError && <p className="error">{saveError}</p>}
          <button className="primary" onClick={saveBible}>Save</button>
          <button onClick={() => setEditing(null)}>Cancel</button>
          <p className="muted small">After changing appearance tags, redraw the character sheets and re-render chapters.</p>
        </div>
      )}

      </section>
      </div>
      </div>
      <StatusBar />
      </div>
    </main>
  )
}

function Field({ label, value, onChange, rows = 1, mono = false }: {
  label: string
  value: string
  onChange: (v: string) => void
  rows?: number
  mono?: boolean
}) {
  return (
    <label className="field">
      <span className="small muted">{label}</span>
      {rows > 1
        ? <textarea className={mono ? 'mono' : undefined} rows={rows} value={value} onChange={(e) => onChange(e.target.value)} />
        : <input className={mono ? 'mono' : undefined} value={value} onChange={(e) => onChange(e.target.value)} />}
    </label>
  )
}

function CharacterForm({ character: c, onChange, actions }: {
  character: Character
  onChange: (patch: (c: Character) => Character) => void
  actions: ReactNode
}) {
  const [aliases, setAliases] = useState((c.aliases ?? []).join(', '))
  const set = <K extends keyof Character>(key: K, value: Character[K]) => onChange((d) => ({ ...d, [key]: value }))
  const setLook = <K extends 'reason' | 'appearance_tags' | 'outfit_tags' | 'entries'>(lid: string, key: K, value: Look[K]) =>
    onChange((d) => ({ ...d, looks: d.looks.map((lk) => (lk.id === lid ? { ...lk, [key]: value } : lk)) }))
  const [lookEntries, setLookEntries] = useState(() => Object.fromEntries(c.looks.map((lk) => [lk.id, (lk.entries ?? []).join(', ')])))
  return (
    <section className="character edit-form">
      <h3>{c.name || c.id} <span className="muted small">{c.id}</span></h3>
      <div className="field-row">
        <Field label="Name" value={c.name} onChange={(v) => set('name', v)} />
        <Field label="Role" value={c.role} onChange={(v) => set('role', v)} />
        <Field label="Gender" value={c.gender} onChange={(v) => set('gender', v)} />
        <Field label="Age" value={c.age ?? ''} onChange={(v) => set('age', v)} />
      </div>
      <Field label="Aliases (comma separated)" value={aliases}
        onChange={(v) => { setAliases(v); set('aliases', v.split(',').map((a) => a.trim()).filter(Boolean)) }} />
      <Field label="Personality" value={c.personality ?? ''} rows={2} onChange={(v) => set('personality', v)} />
      {c.looks.map((lk) => (
        <fieldset className="look-form" key={lk.id}>
          <legend className="mono">{lk.id}</legend>
          <Field label="Reason" value={lk.reason} rows={2} onChange={(v) => setLook(lk.id, 'reason', v)} />
          <Field label="Appearance tags" mono value={lk.appearance_tags} rows={3} onChange={(v) => setLook(lk.id, 'appearance_tags', v)} />
          <Field label="Outfit tags" mono value={lk.outfit_tags} rows={2} onChange={(v) => setLook(lk.id, 'outfit_tags', v)} />
          <Field label="Shows entries (race, faction, items; comma separated ids, drawn before the look)" mono
            value={lookEntries[lk.id] ?? ''}
            onChange={(v) => { setLookEntries({ ...lookEntries, [lk.id]: v }); setLook(lk.id, 'entries', ids(v)) }} />
        </fieldset>
      ))}
      <p className="muted small">After changing appearance or outfit tags, redraw the look's face + body and re-render chapters.</p>
      {actions}
    </section>
  )
}

function EntryForm({ category, entry: e, isNew, bible, onChange, onDelete, actions }: {
  category: EntryCategory
  entry: Entry
  isNew: boolean
  bible: Bible
  onChange: (patch: Partial<Entry>) => void
  onDelete: () => void
  actions: ReactNode
}) {
  const { one, kinds } = CATEGORY[category]
  const [parts, setParts] = useState((e.parts ?? []).join(', '))
  const others = ENTRY_CATEGORIES.flatMap((c) => bible[c] ?? []).filter((o) => o.id && o.id !== e.id)
  return (
    <section className="character edit-form">
      <h3>{e.name || `New ${one}`} {e.id && <span className="muted small">{e.id}</span>}</h3>
      <div className="field-row">
        <Field label="Name" value={e.name} onChange={(v) => onChange({ name: v })} />
        {isNew && <Field label="Id (from the name if empty)" mono value={e.id} onChange={(v) => onChange({ id: v })} />}
        {kinds && <Field label={`Kind (${kinds}, ...)`} value={e.kind ?? ''} onChange={(v) => onChange({ kind: v })} />}
        <label className="field">
          <span className="small muted">Belongs to</span>
          <select value={e.owner ?? ''} onChange={(ev) => onChange({ owner: ev.target.value || null })}>
            <option value="">no one</option>
            {bible.characters.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            {(bible.factions ?? []).filter((f) => f.id && f.id !== e.id).map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
          </select>
        </label>
      </div>
      <Field label="Description (what it is, why it matters)" value={e.description} rows={2}
        onChange={(v) => onChange({ description: v })} />
      <Field label="Tags (how it looks)" mono value={e.tags} rows={3} onChange={(v) => onChange({ tags: v })} />
      {(category === 'abilities' || category === 'others') && (
        <label className="check-field">
          <input type="checkbox" checked={hasPicture(category, e)} onChange={(ev) => onChange({ picture: ev.target.checked })} />
          {category === 'abilities'
            ? 'Has its own picture (using it shows something: an aura, a magic circle, a hologram), drawn with someone using it'
            : 'Has its own picture'}
        </label>
      )}
      {category === 'others' && (
        <label className="check-field">
          <input type="checkbox" checked={!!e.overlay} onChange={(ev) => onChange({ overlay: ev.target.checked })} />
          Screen overlay (a system window or hologram): its picture is drawn on black and pasted over the panels that show it
        </label>
      )}
      <Field label={`Made of (smaller entries drawn first, comma separated ids${others.length ? `: ${others.map((o) => o.id).join(', ')}` : ''})`}
        mono value={parts} onChange={(v) => { setParts(v); onChange({ parts: ids(v) }) }} />
      <p className="muted small">Tags are added to every panel, look and place that shows this {one}; redraw its picture and chapters to update them.</p>
      {actions}
      {!isNew && (
        <button className="danger" onClick={() => {
          if (window.confirm(`Remove ${e.name || e.id} from the bible? Panels that show it lose its tags.`)) onDelete()
        }}>Remove from bible</button>
      )}
    </section>
  )
}
