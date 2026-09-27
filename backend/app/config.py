from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("MANHWA_DATA", ROOT / "data"))
DB_PATH = DATA_DIR / "manhwa.db"

# Chapter settings below are only defaults: they are changed in the UI (settings.CHAPTER_LIMITS).
# Work window, counted past the chapter being read: scripts are written SCRIPT_AHEAD
# ahead and panels drawn DRAW_AHEAD ahead.
SCRIPT_AHEAD = int(os.environ.get("MANHWA_SCRIPT_AHEAD", "2"))
DRAW_AHEAD = int(os.environ.get("MANHWA_DRAW_AHEAD", "1"))
# Chapters read as context when scripting a chapter: earlier ones for continuity, later
# ones for foreshadowing. Novel text is fetched up to (current + SCRIPT_AHEAD +
# NEXT_CONTEXT_CHAPTERS) and no further.
CONTEXT_CHAPTERS = int(os.environ.get("MANHWA_CONTEXT_CHAPTERS", "10"))
NEXT_CONTEXT_CHAPTERS = int(os.environ.get("MANHWA_NEXT_CONTEXT_CHAPTERS", "3"))
# The series bible is designed from the description + this many opening chapters.
BIBLE_CHAPTERS = int(os.environ.get("MANHWA_BIBLE_CHAPTERS", "10"))

# Claude Code CLI (uses the logged-in subscription, no API key).
CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
CLAUDE_MODEL = os.environ.get("MANHWA_CLAUDE_MODEL", "opus")
CLAUDE_EFFORT = os.environ.get("MANHWA_CLAUDE_EFFORT", "default")
CLAUDE_TIMEOUT = int(os.environ.get("MANHWA_CLAUDE_TIMEOUT", "1800"))

# Ollama (local text generation)
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_CONTEXT = int(os.environ.get("MANHWA_OLLAMA_CONTEXT", "32768"))
# Tokens kept free for the answer; a longer prompt is rejected instead of silently truncated.
OLLAMA_OUTPUT_RESERVE = int(os.environ.get("MANHWA_OLLAMA_OUTPUT_RESERVE", "6144"))

# ComfyUI
COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")
COMFY_HOME = Path(os.environ.get("COMFY_HOME", Path.home() / "ComfyUI"))
COMFY_CHECKPOINT = os.environ.get("COMFY_CHECKPOINT", "NoobAI-XL-v1.1.safetensors")
# Few-step distillation LoRA for panels (~12 s instead of ~50 s, but grainy on
# Illustrious). Off by default; set to "dmd2_sdxl_4step_lora_fp16.safetensors" to enable.
COMFY_FAST_LORA = os.environ.get("COMFY_FAST_LORA", "")
COMFY_CLIP_VISION = "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"
COMFY_IPADAPTER = "ip-adapter-plus_sdxl_vit-h.safetensors"
COMFY_IPADAPTER_FACE = "ip-adapter-plus-face_sdxl_vit-h.safetensors"
# Fixes the layout of character sheets; trained for NoobAI-XL (Illustrious-based).
COMFY_OPENPOSE = os.environ.get("COMFY_OPENPOSE", "noob_openpose.safetensors")
ANIME_FACE_CASCADE = COMFY_HOME / "models" / "detection" / "lbpcascade_animeface.xml"

PANEL_W, PANEL_H = 832, 1216
STRIP_WIDTH = 800

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)


def series_dir(series_id: int) -> Path:
    return DATA_DIR / "series" / str(series_id)


def chapter_dir(series_id: int, number: int) -> Path:
    return series_dir(series_id) / f"ch{number:04d}"


def look_dir(series_id: int, look_id: str) -> Path:
    return series_dir(series_id) / "looks" / look_id
