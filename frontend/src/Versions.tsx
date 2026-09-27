import { useState, type ReactNode } from 'react'
import type { HistoryEntry, VersionedImage } from './api'

/** Wraps an action so a failure shows up instead of being swallowed. */
export type Act = (action: () => Promise<unknown>) => void

/** A generated image with Regenerate, and its earlier versions that can be swapped in or deleted. */
export function ImageSlot({ image, label, pending, pendingText = 'drawing…', onRegenerate, onUse, onDelete, className }: {
  image: VersionedImage
  label: string
  pending: boolean
  pendingText?: string
  onRegenerate: () => void
  onUse: (name: string) => void
  onDelete: (name: string) => void
  className?: string
}) {
  const [open, setOpen] = useState(false)
  const n = image.versions.length
  return (
    <div className={`image-slot ${className ?? ''}`}>
      {image.url
        ? <a href={image.url} target="_blank" rel="noreferrer"><img src={image.url} alt={label} /></a>
        : <div className="placeholder">{pending ? `${label}: ${pendingText}` : label}</div>}
      <div className="slot-actions">
        <button disabled={pending && !image.url} onClick={onRegenerate}
          title={image.url ? 'Draw a new one; the current one is kept as an earlier version' : undefined}>
          {image.url ? 'Regenerate' : pending ? 'Queued' : 'Draw'}
        </button>
        {n > 0 && (
          <button className={open ? 'active' : ''} onClick={() => setOpen(!open)}>
            {n} earlier
          </button>
        )}
      </div>
      {open && n > 0 && (
        <div className="versions">
          {image.versions.map((v) => (
            <figure key={v.name}>
              <a href={v.url} target="_blank" rel="noreferrer"><img src={v.url} alt={v.name} /></a>
              <figcaption>
                <button title="Make this the current image" onClick={() => onUse(v.name)}>Use</button>
                <button className="danger" title="Delete this version"
                  onClick={() => { if (window.confirm('Delete this earlier version?')) onDelete(v.name) }}>✕</button>
              </figcaption>
            </figure>
          ))}
        </div>
      )}
    </div>
  )
}

/** Earlier versions of a description (bible item), each can be swapped in or deleted. */
export function DescriptionHistory({ entries, render, onUse, onDelete }: {
  entries: HistoryEntry[] | undefined
  render: (value: HistoryEntry['value']) => ReactNode
  onUse: (index: number) => void
  onDelete: (index: number) => void
}) {
  const [open, setOpen] = useState(false)
  if (!entries?.length) return null
  return (
    <div className="history">
      <button className="link-button small" onClick={() => setOpen(!open)}>
        {open ? '▾' : '▸'} {entries.length} earlier version{entries.length > 1 ? 's' : ''}
      </button>
      {open && entries.map((e, i) => (
        <div className="history-entry" key={`${e.saved_at}-${i}`}>
          <div className="history-head">
            <span className="muted small">{new Date(e.saved_at).toLocaleString()}</span>
            <span>
              <button title="Swap with the current description" onClick={() => onUse(i)}>Use</button>
              <button className="danger" onClick={() => { if (window.confirm('Delete this earlier version?')) onDelete(i) }}>✕</button>
            </span>
          </div>
          <div className="small">{render(e.value)}</div>
        </div>
      ))}
    </div>
  )
}
