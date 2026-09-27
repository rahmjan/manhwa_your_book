from datetime import UTC, datetime
from enum import StrEnum

from sqlmodel import JSON, Column, Field, SQLModel


class ChapterStatus(StrEnum):
    pending = "pending"      # URL known, nothing fetched
    fetched = "fetched"      # text downloaded
    scripted = "scripted"    # Claude produced panel script
    rendered = "rendered"    # all panel images exist
    ready = "ready"          # lettered + stitched strips exist
    failed = "failed"


class Series(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    title: str = ""
    start_url: str
    # The novel's blurb/summary; the bible's art style is derived from it.
    description: str = ""
    # Art theme id (see themes.py): tags added to every panel and prompts for the text model.
    theme: str = "default"
    # Series bible: style, characters, locations, glossary (see prompts/bible.md)
    bible: dict | None = Field(default=None, sa_column=Column(JSON))
    bible_approved: bool = False
    # Look ids queued for a redesign from the chapter that first describes them.
    look_requests: list | None = Field(default=None, sa_column=Column(JSON))
    # Look ids whose missing face/body should be drawn now, independent of any chapter.
    ref_requests: list | None = Field(default=None, sa_column=Column(JSON))
    # Location sheet keys ("<location>/<lighting>") to draw now, independent of any chapter.
    set_requests: list | None = Field(default=None, sa_column=Column(JSON))
    # Entry picture keys ("<category>/<id>") to draw now; new entries are queued automatically.
    entry_requests: list | None = Field(default=None, sa_column=Column(JSON))
    # Earlier values of bible items (see versions.py).
    bible_history: dict | None = Field(default=None, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Chapter(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    series_id: int = Field(foreign_key="series.id", index=True)
    number: int = Field(index=True)  # 1-based position in the reading order
    url: str
    title: str = ""
    text: str = ""
    next_url: str | None = None
    status: ChapterStatus = ChapterStatus.pending
    error: str | None = None
    script: dict | None = Field(default=None, sa_column=Column(JSON))
    strips: list | None = Field(default=None, sa_column=Column(JSON))
    # Asked for from the UI: generated up to ready even outside the reading window
    # (the only way chapters get generated when automatic generation is off).
    requested: bool = False
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Progress(SQLModel, table=True):
    series_id: int = Field(foreign_key="series.id", primary_key=True)
    chapter_number: int = 1
    scroll: float = 0.0  # 0..1 within the chapter
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
