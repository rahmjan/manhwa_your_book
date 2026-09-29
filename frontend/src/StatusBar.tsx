import { useEffect, useState } from 'react'
import { api, type ChapterSettings, type LaneProgress, type LocalModel, type OllamaModel, type OllamaStats } from './api'
import { usePoll } from './usePoll'

export const modelLabel = (m: string) => (m === 'claude' ? 'Claude (CLI)' : m.replace(/\.(safetensors|gguf)$/, ''))
const claudeEfforts = ['default', 'low', 'medium', 'high', 'xhigh', 'max']
const chapterFields: { key: keyof ChapterSettings; label: string }[] = [
  { key: 'script_ahead', label: 'Scripts ahead' },
  { key: 'draw_ahead', label: 'Drawings ahead' },
  { key: 'context_chapters', label: 'Earlier chapters read per script' },
  { key: 'next_context_chapters', label: 'Following chapters read per script' },
  { key: 'bible_chapters', label: 'Chapters read for the series bible' },
]

function elapsed(since: number) {
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - since))
  const label = seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`
  return { seconds, label }
}

function tokenRate(count: number | null, duration: number | null) {
  return count !== null && duration !== null && duration > 0
    ? ` · ${(count * 1e9 / duration).toFixed(1)} tokens/s` : ''
}

function OllamaStatistics({ stats }: { stats: OllamaStats }) {
  return (
    <div className="ollama-stats small">
      <b>Last Ollama response · {stats.model} · {new Date(stats.finished_at * 1000).toLocaleTimeString()}</b>
      {stats.prompt_eval_count !== null && (
        <p>Prompt: {stats.prompt_eval_count.toLocaleString()} tokens
          {tokenRate(stats.prompt_eval_count, stats.prompt_eval_duration)}
        </p>
      )}
      {stats.eval_count !== null && (
        <p>Generated: {stats.eval_count.toLocaleString()} tokens
          {tokenRate(stats.eval_count, stats.eval_duration)}
        </p>
      )}
      {stats.load_duration !== null && stats.total_duration !== null && (
        <p>Load: {(stats.load_duration / 1e9).toFixed(1)}s · Total: {(stats.total_duration / 1e9).toFixed(1)}s</p>
      )}
      {stats.done_reason === 'length' && <p className="warn">Stopped at output/context limit; response may be incomplete.</p>}
    </div>
  )
}

function Activity({ what, since, progress, paused }: {
  what: string | null; since: number | null; progress?: LaneProgress; paused: boolean
}) {
  if (paused) return <span className="warn">stopped</span>
  if (!what) return <span className="muted">idle</span>
  // Sampler steps have a known end; generated tokens stop whenever the model is done, so no %.
  const pct = progress?.unit === 'steps' && progress.max ? Math.round((100 * progress.value) / progress.max) : null
  const duration = since === null ? null : elapsed(since)
  return (
    <span className="activity">
      {what}
      {pct !== null && (
        <>
          <span className="bar"><span style={{ width: `${pct}%` }} /></span>
          <span className="pct">{pct}%</span>
        </>
      )}
      {progress?.unit === 'tokens' && <span className="muted"> · {progress.value.toLocaleString()} tokens</span>}
      {duration && <span className="muted"> · {duration.label}</span>}
      {progress?.unit === 'tokens' && duration && duration.seconds > 0 && progress.value > 0 && (
        <span className="muted" title="Average tokens per second since the job started (including loading)">
          {' · '}{(progress.value / duration.seconds).toFixed(2)} tokens/s
        </span>
      )}
    </span>
  )
}

export default function StatusBar() {
  const { data, refresh } = usePoll(api.status, 2000, () => true, [])
  const [models, setModels] = useState<string[]>([])
  const [imageModels, setImageModels] = useState<string[]>([])
  const [designModels, setDesignModels] = useState<{ options: string[]; auto: { places?: string; things?: string } }>({ options: [], auto: {} })
  const { places: autoPlaces, things: autoThings } = designModels.auto
  const [claudeModels, setClaudeModels] = useState<string[]>([])
  const [catalog, setCatalog] = useState<LocalModel[]>([])
  const [ollamaCatalog, setOllamaCatalog] = useState<OllamaModel[]>([])
  const [ollamaInstalled, setOllamaInstalled] = useState<string[]>([])
  const [ollamaNotes, setOllamaNotes] = useState<Record<string, string>>({})
  const [ollamaError, setOllamaError] = useState<string | null>(null)
  const [error, setError] = useState<{ scope: 'drawing' | 'text' | 'chapters'; message: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [providerView, setProviderView] = useState<'comfy' | 'ollama' | null>(null)
  useEffect(() => {
    if (!data?.worker.comfy) return
    api.imageModels().then((r) => setImageModels(r.options),
      (e) => setError({ scope: 'drawing', message: String(e) }))
    api.designModels().then(setDesignModels, (e) => setError({ scope: 'drawing', message: String(e) }))
  }, [data?.worker.comfy])
  useEffect(() => {
    const update = () => {
      api.localModels().then(setCatalog, (e) => setError({ scope: 'text', message: String(e) }))
      api.textModels().then((r) => {
        setModels(r.options)
        setClaudeModels(r.claude_models)
      }, (e) => setError({ scope: 'text', message: String(e) }))
      api.ollamaModels().then((r) => {
        setOllamaInstalled(r.installed)
        setOllamaNotes(r.notes)
        setOllamaCatalog(r.catalog)
        setOllamaError(null)
      }, (e) => {
        setOllamaInstalled([])
        setOllamaError(String(e))
      })
    }
    update()
    const timer = setInterval(update, 3000)
    return () => clearInterval(timer)
  }, [])
  if (!data) return null
  const current = data
  const w = data.worker
  async function change(action: () => Promise<unknown>, scope: 'drawing' | 'text' | 'chapters' = 'text') {
    setBusy(true)
    setError(null)
    try {
      await action()
      await refresh()
      return true
    } catch (e) {
      setError({ scope, message: String(e) })
      return false
    } finally {
      setBusy(false)
    }
  }
  const toggle = (lane: 'claude' | 'gpu') =>
    change(() => api.setLane(lane, current.paused[lane]), lane === 'gpu' ? 'drawing' : 'text')
  async function selectTextModel(model: string) {
    if (await change(() => api.setTextModel(model))) setProviderView(null)
  }
  async function catalogAction(action: () => Promise<unknown>) {
    await change(action)
    api.localModels().then(setCatalog, (e) => setError({ scope: 'text', message: String(e) }))
  }
  async function ollamaAction(action: () => Promise<unknown>) {
    if (await change(action)) {
      api.ollamaModels().then((r) => {
        setOllamaInstalled(r.installed)
        setOllamaNotes(r.notes)
        setOllamaCatalog(r.catalog)
        setOllamaError(null)
      }, (e) => setOllamaError(String(e)))
    }
  }
  const removeOllama = (name: string) => {
    if (window.confirm(`Remove ${name} from Ollama?`)) void ollamaAction(() => api.deleteOllamaModel(name))
  }
  const options = models.includes(data.text_model) ? models : [data.text_model, ...models]
  const localModels = options.filter((m) => m !== 'claude' && !m.startsWith('ollama:'))
  const activeProvider = data.text_model === 'claude' ? 'claude' : data.text_model.startsWith('ollama:') ? 'ollama' : 'comfy'
  const provider = providerView ?? activeProvider
  return (
    <aside className="generation-sidebar">
      <section className="statusbar">
      <div className="card-heading">
        <h2>Drawing</h2>
        <span className="comfy-status">
          <span className={w.comfy ? 'dot ok' : 'dot bad'} />
          ComfyUI {w.comfy ? 'online' : 'offline'}
        </span>
      </div>
      <div className="lane-row">
        <button className="lane" disabled={busy} onClick={() => toggle('gpu')} title="Drawing (cancels the image in progress and frees VRAM)">
          {data.paused.gpu ? 'Start' : 'Stop'}
        </button>
        <Activity what={w.gpu} since={w.since.gpu} progress={data.progress.gpu} paused={data.paused.gpu} />
      </div>
      {w.gpu_error && <div className="error small">{w.gpu_error}</div>}
      {error?.scope === 'drawing' && <p className="error small">{error.message}</p>}
      <label className="model-field">
        Drawing checkpoint
        <select className="lane" value={data.image_model} disabled={busy || !w.comfy}
          onChange={(e) => change(() => api.setImageModel(e.target.value), 'drawing')}>
          {(imageModels.includes(data.image_model) ? imageModels : [data.image_model, ...imageModels])
            .map((m) => <option key={m} value={m}>{modelLabel(m)}</option>)}
        </select>
      </label>
      <label className="model-field">
        Places &amp; things
        <select className="lane" value={data.design_model} disabled={busy || !w.comfy}
          onChange={(e) => change(() => api.setDesignModel(e.target.value), 'drawing')}>
          <option value="auto">Automatic ({!autoPlaces || !autoThings ? 'drawing checkpoint'
            : autoPlaces === autoThings ? modelLabel(autoPlaces)
            : `${modelLabel(autoPlaces)} for places, ${modelLabel(autoThings)} for things`})</option>
          <option value="">Drawing checkpoint (tags)</option>
          {designModels.options.map((m) => <option key={m} value={m}>{modelLabel(m)}</option>)}
        </select>
      </label>
      <p className="hint small">Location sheets, pictures of items and panels without characters are drawn
        with this model from plain sentences; characters and the panels showing them use the drawing checkpoint.</p>
      </section>
      <section className="statusbar">
      <h2>Text</h2>
      <div className="lane-row">
        <button className="lane" disabled={busy} onClick={() => toggle('claude')} title="Fetching and scripts (cancels the call in progress)">
          {data.paused.claude ? 'Start' : 'Stop'}
        </button>
        <Activity what={w.claude} since={w.since.claude} progress={data.progress.claude} paused={data.paused.claude} />
      </div>
      {w.claude_error && <div className="error small">{w.claude_error}</div>}
      {error?.scope === 'text' && <p className="error small">{error.message}</p>}
      {activeProvider === 'ollama' && data.ollama_live && (
        <p className="hint small">
          Ollama: {data.ollama_live.thinking_chars.toLocaleString()} characters of reasoning,{' '}
          {data.ollama_live.output_chars.toLocaleString()} of output
        </p>
      )}
      <label className="model-field">
        Text generator
        <select className="lane" value={provider} disabled={busy}
          onChange={(e) => {
            if (e.target.value === 'comfy' || e.target.value === 'ollama') setProviderView(e.target.value)
            else {
              setProviderView(null)
              void selectTextModel('claude')
            }
          }}>
          <option value="claude">Claude CLI</option>
          <option value="comfy">ComfyUI</option>
          <option value="ollama">Ollama</option>
        </select>
      </label>
      {provider === 'claude' ? (
        <>
        <label className="model-field">
          Claude CLI model
          <select className="lane" value={data.claude_model} disabled={busy}
            onChange={(e) => change(() => api.setClaudeModel(e.target.value))}>
            {(claudeModels.includes(data.claude_model) ? claudeModels : [data.claude_model, ...claudeModels])
              .map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        <label className="model-field">
          Claude thinking effort
          <select className="lane" value={data.claude_effort} disabled={busy}
            onChange={(e) => change(() => api.setClaudeEffort(e.target.value))}>
            {(claudeEfforts.includes(data.claude_effort)
              ? claudeEfforts : [data.claude_effort, ...claudeEfforts])
              .map((effort) => <option key={effort} value={effort}>{effort === 'default' ? 'Default (Claude CLI)' : effort}</option>)}
          </select>
        </label>
        </>
      ) : provider === 'ollama' ? (
        <>
        {activeProvider !== 'ollama' && (
          <p className="hint small">{activeProvider === 'claude' ? 'Claude CLI' : 'ComfyUI'} remains active until you select an Ollama model.</p>
        )}
        {ollamaError && <p className="error small">Ollama unavailable: {ollamaError}</p>}
        <label className="model-field">
          Ollama text model
          <select className="lane" value={activeProvider === 'ollama' ? data.text_model : ''}
            disabled={busy || !!ollamaError || ollamaInstalled.length === 0}
            onChange={(e) => { if (e.target.value) void selectTextModel(e.target.value) }}>
            {activeProvider !== 'ollama' && <option value="">Select a model</option>}
            {(activeProvider === 'ollama' && !ollamaInstalled.includes(data.text_model.slice(7))
              ? [data.text_model.slice(7), ...ollamaInstalled] : ollamaInstalled)
              .map((m) => <option key={m} value={`ollama:${m}`}>{m}</option>)}
          </select>
        </label>
        {ollamaInstalled.length === 0 && !ollamaError && <p className="hint small">No Ollama models installed. Download one in the card below.</p>}
        </>
      ) : (
        <>
        {activeProvider !== 'comfy' && (
          <p className="hint small">{activeProvider === 'claude' ? 'Claude CLI' : 'Ollama'} remains active until you select a ComfyUI model.</p>
        )}
        <label className="model-field">
          ComfyUI text model
          <select className="lane" value={activeProvider !== 'comfy' ? '' : data.text_model}
            disabled={busy || !w.comfy || localModels.length === 0}
            onChange={(e) => { if (e.target.value) void selectTextModel(e.target.value) }}>
            {activeProvider !== 'comfy' && <option value="">Select a model</option>}
            {localModels.map((m) => <option key={m} value={m}>{modelLabel(m)}</option>)}
          </select>
        </label>
        {localModels.length === 0 && <p className="hint small">No local text models installed. Download one in the card below.</p>}
        </>
      )}
      {provider === 'ollama' && data.ollama_last && <OllamaStatistics stats={data.ollama_last} />}
      <p className="hint small">Model changes take effect on the next text job. Local text and drawing take turns on the GPU; the previous model is unloaded before switching.</p>
      </section>
      <section className="statusbar">
      <h2>Chapters</h2>
      <label className="check-field">
        <input type="checkbox" checked={!data.auto_generate} disabled={busy}
          onChange={(e) => change(() => api.setAutoGenerate(!e.target.checked), 'chapters')} />
        Disable automatic generation
      </label>
      {chapterFields.map(({ key, label }) => {
        const [low, high] = data.chapter_limits[key]
        const ahead = key === 'script_ahead' || key === 'draw_ahead'
        return (
          <label className="model-field" key={key}>
            {label}
            <select className="lane" value={data.chapter_settings[key]} disabled={busy || (ahead && !data.auto_generate)}
              onChange={(e) => change(() => api.setChapterSettings({ [key]: Number(e.target.value) }), 'chapters')}>
              {Array.from({ length: high - low + 1 }, (_, i) => low + i)
                .map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
        )
      })}
      {error?.scope === 'chapters' && <p className="error small">{error.message}</p>}
      {!data.auto_generate && (
        <p className="hint small">
          Chapters are only scripted and drawn when you ask: <b>Generate</b> in the chapter list or in the reader.
          The series bible is still designed automatically.
        </p>
      )}
      <p className="hint small">
        Counted past the chapter you are reading. Novel text is fetched up to{' '}
        {data.chapter_settings.script_ahead + data.chapter_settings.next_context_chapters} chapters ahead
        (and the first {data.chapter_settings.bible_chapters} for the bible).
        {data.chapter_settings.draw_ahead > data.chapter_settings.script_ahead
          && ' Drawing can only run as far ahead as the scripts.'}
      </p>
      </section>
      {provider === 'ollama' && (
        <section className="statusbar">
          <h2>Ollama text models</h2>
          {ollamaCatalog.map((m) => {
            const installed = m.installed_as
            const selected = !!installed && data.text_model === `ollama:${installed}`
            return (
              <div className="model-card" key={m.name}>
                <b>{m.name}</b>
                {m.note && <p className="hint small">{m.note}</p>}
                {m.downloading && (
                  <p className="hint small">
                    {m.status}{m.total > 0 ? ` ${Math.round(100 * m.completed / m.total)}%` : ''}
                  </p>
                )}
                {m.error && <p className="error small">{m.error}</p>}
                <div className="model-actions">
                  {!installed && !m.downloading && (
                    <button disabled={busy || !!ollamaError} onClick={() => void ollamaAction(() => api.downloadOllamaModel(m.name))}>
                      {m.error ? 'Retry download' : 'Download'}
                    </button>
                  )}
                  {installed && (
                    <button disabled={busy || !!ollamaError || selected}
                      onClick={() => { void selectTextModel(`ollama:${installed}`) }}>
                      {selected ? 'In use' : 'Use'}
                    </button>
                  )}
                  {installed && (
                    <button disabled={busy || !!ollamaError || selected} onClick={() => removeOllama(installed)}>
                      Remove
                    </button>
                  )}
                </div>
              </div>
            )
          })}
          {ollamaInstalled.filter((name) => !ollamaCatalog.some((m) => m.installed_as === name)).map((name) => {
            const selected = data.text_model === `ollama:${name}`
            return (
              <div className="model-card" key={name}>
                <b>{name}</b>
                {ollamaNotes[name] && <p className="hint small">{ollamaNotes[name]}</p>}
                <div className="model-actions">
                  <button disabled={busy || selected} onClick={() => { void selectTextModel(`ollama:${name}`) }}>
                    {selected ? 'In use' : 'Use'}
                  </button>
                  <button disabled={busy || selected} onClick={() => removeOllama(name)}>Remove</button>
                </div>
              </div>
            )
          })}
        </section>
      )}
      {provider === 'comfy' && (
        <section className="statusbar">
          <h2>ComfyUI text models</h2>
          {catalog.map((m) => (
          <div className="model-card" key={m.id}>
            <b>{m.label}</b>
            <p className="hint small">{m.filename}</p>
            {m.downloading && (
              <p className="hint small">
                Downloading {Math.round(100 * m.downloaded_bytes / m.size_bytes)}%
                {' '}({(m.downloaded_bytes / 1024 ** 3).toFixed(2)} / {(m.size_bytes / 1024 ** 3).toFixed(2)} GiB)
              </p>
            )}
            {m.error && <p className="error small">{m.error}</p>}
            {m.file_exists && !m.installed && <p className="error small">File has the wrong size; remove it to download again.</p>}
            <div className="model-actions">
              {!m.file_exists && !m.downloading && (
                <button disabled={busy} onClick={() => catalogAction(() => api.downloadModel(m.id))}>
                  {m.error ? 'Retry download' : 'Download'}
                </button>
              )}
              {m.installed && (
                  <button disabled={busy || !w.comfy || data.text_model === m.filename}
                    onClick={() => { void selectTextModel(m.filename) }}>
                    {data.text_model === m.filename ? 'In use' : 'Use'}
                  </button>
              )}
              {m.file_exists && (
                  <button disabled={busy || data.text_model === m.filename || !!w.claude || m.downloading}
                    onClick={() => {
                      if (window.confirm(`Remove ${m.label} from disk?`)) catalogAction(() => api.removeModel(m.id))
                    }}>Remove</button>
              )}
            </div>
          </div>
          ))}
          {localModels.filter((m) => !catalog.some((entry) => entry.filename === m))
          .map((m) => (
            <div className="model-card" key={m}>
              <b>{modelLabel(m)}</b>
              <p className="hint small">Already installed in ComfyUI</p>
              <div className="model-actions">
                <button disabled={busy || data.text_model === m}
                  onClick={() => { void selectTextModel(m) }}>
                  {data.text_model === m ? 'In use' : 'Use'}
                </button>
                <button disabled={busy || data.text_model === m || !!w.claude || !m.endsWith('.safetensors')}
                  onClick={() => {
                    if (window.confirm(`Remove ${m} from disk?`)) catalogAction(() => api.removeInstalledModel(m))
                  }}>Remove</button>
              </div>
            </div>
          ))}
        </section>
      )}
    </aside>
  )
}
