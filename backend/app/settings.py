"""User settings changed from the UI, kept in DATA_DIR/settings.json."""

import json
from contextlib import contextmanager

from . import config

_FILE = config.DATA_DIR / "settings.json"
CLAUDE = "claude"
OLLAMA_PREFIX = "ollama:"

AUTO = "auto"
CLAUDE_MODELS = ("opus", "sonnet", "haiku")
CLAUDE_EFFORTS = ("default", "low", "medium", "high", "xhigh", "max")
# Chapter settings: key -> (min, max)
CHAPTER_LIMITS = {
    "bible_chapters": (1, 20),  # opening chapters the series bible is designed from
    "context_chapters": (0, 20),  # earlier chapters read for continuity when scripting
    "next_context_chapters": (0, 10),  # later chapters read for foreshadowing; also how far text is fetched
    "script_ahead": (0, 10),  # chapters past the one being read that get scripted
    "draw_ahead": (0, 10),  # chapters past the one being read that get drawn
}

# text_model: "claude", "ollama:<model name>", or a ComfyUI text_encoders file.
_settings = {"text_model": CLAUDE, "claude_model": config.CLAUDE_MODEL,
             "claude_effort": config.CLAUDE_EFFORT,
             "image_model": config.COMFY_CHECKPOINT,
             # Model for location sheets and pictures of things: a diffusion_models file, AUTO (the
             # best installed one) or "" (the checkpoint, from tags).
             "design_model": AUTO,
             "bible_chapters": config.BIBLE_CHAPTERS,
             "context_chapters": config.CONTEXT_CHAPTERS,
             "next_context_chapters": config.NEXT_CONTEXT_CHAPTERS,
             "script_ahead": config.SCRIPT_AHEAD,
             "draw_ahead": config.DRAW_AHEAD,
             # False: chapters are only generated when requested from the UI.
             "auto_generate": True}
if _FILE.exists():
    _settings.update(json.loads(_FILE.read_text()))


@contextmanager
def override(key: str, value):
    """Use another value for key in this block, without saving it."""
    old = _settings[key]
    _settings[key] = value
    try:
        yield
    finally:
        _settings[key] = old


def get(key: str):
    return _settings[key]


def set(key: str, value) -> None:
    _settings[key] = value
    _FILE.write_text(json.dumps(_settings, indent=2))
