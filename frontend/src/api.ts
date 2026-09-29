export type ChapterStatus = 'pending' | 'fetched' | 'scripted' | 'rendered' | 'ready' | 'failed'

export interface Look {
  id: string
  based_on: string | null
  reason: string
  appearance_tags: string
  outfit_tags: string
  /** Race, faction and items the look shows; drawn before the look. */
  entries?: string[]
  first_chapter?: number
}

export interface Character {
  id: string
  name: string
  role: string
  gender: string
  age?: string
  personality?: string
  aliases?: string[]
  first_chapter?: number
  looks: Look[]
}

/** Bible entries besides characters and locations, each list keyed by its category. */
export const ENTRY_CATEGORIES = [
  'items', 'abilities', 'factions', 'races', 'monsters', 'animals', 'materials', 'others',
] as const
export type EntryCategory = typeof ENTRY_CATEGORIES[number]

/** Like a glossary entry with a picture; its parts are smaller entries, drawn before it. */
export interface Entry {
  id: string; name: string; description: string; owner?: string | null; tags: string
  kind?: string; parts?: string[]; first_chapter?: number
  /** Abilities and others only: whether it gets a picture of its own (see hasPicture). */
  picture?: boolean
  /** Others only: a system window or hologram, pasted over the panels that show it. */
  overlay?: boolean
}

/** Mirrors bible.has_picture: abilities without the flag get no picture, everything else does. */
export const hasPicture = (category: EntryCategory, e: Entry) => e.picture ?? category !== 'abilities'

export type Bible = BibleBase & Partial<Record<EntryCategory, Entry[]>>

interface BibleBase {
  title: string
  genre?: string
  synopsis?: string
  style: {
    description: string; positive_prefix: string; negative: string; palette?: string
    setting_tags?: string; setting_negative?: string
  }
  characters: Character[]
  locations: Location[]
}

/** A lighting of a location: each is drawn once as a location sheet and reused by its scenes. */
export interface Lighting { id: string; tags: string }
export interface Location {
  id: string; name: string; tags: string; other_setting?: boolean; lightings?: Lighting[]; entries?: string[]
}
/** A stretch of a chapter in one place and light; scripts from before scenes have none. */
export interface Scene { id: string; location: string; lighting: string; lighting_tags: string; description?: string }

export interface ImageVersion { name: string; url: string }
/** A generated image (url null until drawn) with its earlier versions, newest first. */
export interface VersionedImage { url: string | null; versions: ImageVersion[] }
export interface HistoryEntry { saved_at: string; value: Record<string, unknown> }
export type RefPart = 'face' | 'body'

export interface Theme { id: string; name: string; description: string }

export interface SeriesSummary { id: number; title: string; chapter: number; has_bible: boolean }

export interface Series {
  id: number
  title: string
  start_url: string
  description: string
  /** Art theme id (see /api/themes). */
  theme: string
  bible_chapters: number
  text_model: string
  bible: Bible | null
  look_requests: string[]
  ref_requests: string[]
  refs: Record<string, Record<RefPart, VersionedImage>>
  set_requests: string[]
  /** Location sheets, keyed "<location id>/<lighting id>". */
  sets: Record<string, VersionedImage>
  entry_requests: string[]
  /** Entry pictures, keyed by entry id. */
  entries: Record<string, VersionedImage>
  /** Earlier values of bible items, keyed "style", "character:<id>", "look:<id>" or "<category>:<id>". */
  history: Record<string, HistoryEntry[]>
  progress: { chapter_number: number; scroll: number }
  chapters: { number: number; title: string; status: ChapterStatus; error: string | null; requested: boolean }[]
}

export interface Bubble { speakers: string[]; type: string; text: string }
export interface CastMember { look: string; character: string; position: string; pose: string }
/** A monster or animal of the bible in a panel, drawn from its picture like the cast. */
export interface Creature { entry: string; position: string; pose: string }
export interface Panel {
  shot: string; scene?: string; location?: string; cast: CastMember[]; creatures?: Creature[]; entries?: string[]
  action: string; art_prompt: string; bubbles: Bubble[]
}

export interface Chapter {
  number: number
  title: string
  status: ChapterStatus
  error: string | null
  script: { chapter_title: string; summary: string; scenes?: Scene[]; panels: Panel[] } | null
  strips: string[]
  panels: VersionedImage[]  // one per script panel
  has_next: boolean
  requested: boolean
  text: string | null
}

export type ChapterAction = 'delete' | 'rescript' | 'redraw' | 'reletter' | 'generate'

export interface LaneProgress { value: number; max: number; unit: 'steps' | 'tokens' }

export interface OllamaStats {
  model: string
  finished_at: number
  done_reason: string | null
  prompt_eval_count: number | null
  eval_count: number | null
  prompt_eval_duration: number | null
  eval_duration: number | null
  load_duration: number | null
  total_duration: number | null
}

export interface Status {
  worker: {
    claude: string | null; gpu: string | null; comfy: boolean; claude_error: string | null; gpu_error: string | null
    since: { claude: number | null; gpu: number | null }
  }
  progress: { claude?: LaneProgress; gpu?: LaneProgress }
  ollama_live: { model: string; thinking_chars: number; output_chars: number } | null
  ollama_last: OllamaStats | null
  paused: { claude: boolean; gpu: boolean }
  text_model: string
  claude_model: string
  claude_effort: string
  image_model: string
  design_model: string
  chapter_settings: ChapterSettings
  chapter_limits: Record<keyof ChapterSettings, [number, number]>
  auto_generate: boolean
}

export interface ChapterSettings {
  bible_chapters: number
  context_chapters: number
  next_context_chapters: number
  script_ahead: number
  draw_ahead: number
}

export interface LocalModel {
  id: string
  label: string
  filename: string
  size_bytes: number
  file_exists: boolean
  installed: boolean
  downloading: boolean
  downloaded_bytes: number
  error: string | null
}

export interface OllamaModel {
  name: string
  note: string
  installed_as: string | null
  downloading: boolean
  completed: number
  total: number
  status: string
  error: string | null
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: init?.body ? { 'content-type': 'application/json' } : undefined,
  })
  if (!res.ok) throw new Error(`${res.status} ${(await res.text()).slice(0, 200)}`)
  return res.json()
}

export const api = {
  status: () => req<Status>('/api/status'),
  textModels: () => req<{ selected: string; options: string[]; claude_models: string[] }>('/api/text-models'),
  setTextModel: (text_model: string) =>
    req('/api/text-model', { method: 'PUT', body: JSON.stringify({ text_model }) }),
  setClaudeModel: (model: string) =>
    req('/api/claude-model', { method: 'PUT', body: JSON.stringify({ model }) }),
  setClaudeEffort: (effort: string) =>
    req('/api/claude-effort', { method: 'PUT', body: JSON.stringify({ effort }) }),
  setChapterSettings: (values: Partial<ChapterSettings>) =>
    req('/api/chapter-settings', { method: 'PUT', body: JSON.stringify(values) }),
  setAutoGenerate: (enabled: boolean) =>
    req('/api/auto-generate', { method: 'PUT', body: JSON.stringify({ enabled }) }),
  imageModels: () => req<{ options: string[] }>('/api/image-models'),
  setImageModel: (model: string) =>
    req('/api/image-model', { method: 'PUT', body: JSON.stringify({ model }) }),
  designModels: () => req<{ options: string[]; auto: { places?: string; things?: string } }>('/api/design-models'),
  setDesignModel: (model: string) =>
    req('/api/design-model', { method: 'PUT', body: JSON.stringify({ model }) }),
  localModels: () => req<LocalModel[]>('/api/local-models'),
  ollamaModels: () => req<{ installed: string[]; notes: Record<string, string>; catalog: OllamaModel[] }>('/api/ollama/models'),
  downloadOllamaModel: (name: string) =>
    req(`/api/ollama/models/${encodeURIComponent(name)}/download`, { method: 'POST' }),
  deleteOllamaModel: (name: string) =>
    req(`/api/ollama/models/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  downloadModel: (id: string) => req(`/api/local-models/${encodeURIComponent(id)}/download`, { method: 'POST' }),
  removeModel: (id: string) => req(`/api/local-models/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  removeInstalledModel: (filename: string) =>
    req('/api/text-model/remove', { method: 'POST', body: JSON.stringify({ filename }) }),
  setLane: (lane: 'claude' | 'gpu', running: boolean) =>
    req(`/api/worker/${lane}?running=${running}`, { method: 'PUT' }),
  listSeries: () => req<SeriesSummary[]>('/api/series'),
  themes: () => req<Theme[]>('/api/themes'),
  addSeries: (url: string, description = '', theme = 'default') =>
    req<{ id: number }>('/api/series', { method: 'POST', body: JSON.stringify({ url, description, theme }) }),
  series: (id: number) => req<Series>(`/api/series/${id}`),
  renameSeries: (id: number, title: string) =>
    req(`/api/series/${id}`, { method: 'PATCH', body: JSON.stringify({ title }) }),
  setTheme: (id: number, theme: string) =>
    req(`/api/series/${id}`, { method: 'PATCH', body: JSON.stringify({ theme }) }),
  chapter: (id: number, n: number) => req<Chapter>(`/api/series/${id}/chapters/${n}`),
  saveProgress: (id: number, chapter_number: number, scroll: number) =>
    req(`/api/series/${id}/progress`, { method: 'PUT', body: JSON.stringify({ chapter_number, scroll }) }),
  saveBible: (id: number, bible: Bible) =>
    req(`/api/series/${id}/bible`, { method: 'PUT', body: JSON.stringify(bible) }),
  regenerateBible: (id: number) =>
    req(`/api/series/${id}/bible/regenerate`, { method: 'POST' }),
  regenerate: (id: number, n: number, step: Exclude<ChapterAction, 'delete'>) =>
    req(`/api/series/${id}/chapters/${n}/regenerate?step=${step}`, { method: 'POST' }),
  chapterActions: (id: number, numbers: number[], action: ChapterAction) =>
    req<{ results: Record<string, string> }>(`/api/series/${id}/chapters/actions`, {
      method: 'POST', body: JSON.stringify({ numbers, action }),
    }),
  deleteSeries: (id: number) => req(`/api/series/${id}`, { method: 'DELETE' }),
  regenerateLook: (id: number, lookId: string) =>
    req(`/api/series/${id}/looks/${lookId}/regenerate`, { method: 'POST' }),
  drawRefs: (id: number, redraw: boolean) =>
    req(`/api/series/${id}/refs/draw?redraw=${redraw}`, { method: 'POST' }),
  drawLookRefs: (id: number, lookId: string, part: RefPart | 'all', redraw: boolean) =>
    req(`/api/series/${id}/looks/${lookId}/refs/draw?part=${part}&redraw=${redraw}`, { method: 'POST' }),
  useRefVersion: (id: number, lookId: string, part: RefPart, name: string) =>
    req(`/api/series/${id}/looks/${lookId}/refs/${part}/versions/${name}/use`, { method: 'POST' }),
  deleteRefVersion: (id: number, lookId: string, part: RefPart, name: string) =>
    req(`/api/series/${id}/looks/${lookId}/refs/${part}/versions/${name}`, { method: 'DELETE' }),
  redrawSetPanels: (id: number, locationId: string, lightingId: string) =>
    req<{ redrawn: Record<string, number> }>(`/api/series/${id}/locations/${locationId}/lightings/${lightingId}/redraw-panels`, { method: 'POST' }),
  drawSet: (id: number, locationId: string, lightingId: string) =>
    req(`/api/series/${id}/locations/${locationId}/lightings/${lightingId}/draw?redraw=true`, { method: 'POST' }),
  useSetVersion: (id: number, locationId: string, lightingId: string, name: string) =>
    req(`/api/series/${id}/locations/${locationId}/lightings/${lightingId}/versions/${name}/use`, { method: 'POST' }),
  deleteSetVersion: (id: number, locationId: string, lightingId: string, name: string) =>
    req(`/api/series/${id}/locations/${locationId}/lightings/${lightingId}/versions/${name}`, { method: 'DELETE' }),
  drawEntry: (id: number, entryId: string) =>
    req(`/api/series/${id}/entries/${entryId}/draw?redraw=true`, { method: 'POST' }),
  useEntryVersion: (id: number, entryId: string, name: string) =>
    req(`/api/series/${id}/entries/${entryId}/versions/${name}/use`, { method: 'POST' }),
  deleteEntryVersion: (id: number, entryId: string, name: string) =>
    req(`/api/series/${id}/entries/${entryId}/versions/${name}`, { method: 'DELETE' }),
  regeneratePanel: (id: number, n: number, i: number) =>
    req(`/api/series/${id}/chapters/${n}/panels/${i}/regenerate`, { method: 'POST' }),
  usePanelVersion: (id: number, n: number, i: number, name: string) =>
    req(`/api/series/${id}/chapters/${n}/panels/${i}/versions/${name}/use`, { method: 'POST' }),
  deletePanelVersion: (id: number, n: number, i: number, name: string) =>
    req(`/api/series/${id}/chapters/${n}/panels/${i}/versions/${name}`, { method: 'DELETE' }),
  useBibleVersion: (id: number, key: string, index: number) =>
    req(`/api/series/${id}/history/${encodeURIComponent(key)}/${index}/use`, { method: 'POST' }),
  deleteBibleVersion: (id: number, key: string, index: number) =>
    req(`/api/series/${id}/history/${encodeURIComponent(key)}/${index}`, { method: 'DELETE' }),
}
