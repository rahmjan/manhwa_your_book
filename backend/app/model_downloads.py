"""Verified stock-ComfyUI text models available for one-click installation."""

import asyncio
import hashlib
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import config

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    filename: str
    url: str
    size: int
    sha256: str


CATALOG = {
    "qwen3.5-2b": Model(
        id="qwen3.5-2b",
        label="Qwen3.5 2B BF16 (4.24 GiB)",
        filename="qwen3.5_2b_bf16.safetensors",
        url="https://huggingface.co/Comfy-Org/Qwen3.5/resolve/main/text_encoders/qwen3.5_2b_bf16.safetensors",
        size=4548221488,
        sha256="aa33250c4fc64891ddfaba3a314fd9542ea371843c387178b425fbcc5ed680b1",
    ),
}

_tasks: dict[str, asyncio.Task] = {}
_progress: dict[str, int] = {}
_errors: dict[str, str] = {}


def _path(model: Model) -> Path:
    return config.COMFY_HOME / "models" / "text_encoders" / model.filename


def list_models() -> list[dict]:
    items = []
    for model in CATALOG.values():
        path = _path(model)
        try:
            size = path.stat().st_size if path.is_file() else None
        except FileNotFoundError:
            size = None
        task = _tasks.get(model.id)
        items.append({
            "id": model.id, "label": model.label, "filename": model.filename,
            "size_bytes": model.size,
            "file_exists": size is not None,
            "installed": size == model.size,
            "downloading": bool(task and not task.done()),
            "downloaded_bytes": _progress.get(model.id, 0),
            "error": _errors.get(model.id),
        })
    return items


async def _download(model: Model) -> None:
    dest = _path(model)
    partial = dest.with_name(dest.name + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(dest.parent).free < model.size:
            raise OSError(f"Not enough disk space for {model.label}")
        digest = hashlib.sha256()
        _progress[model.id] = 0
        async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(30, read=120)) as client:
            async with client.stream("GET", model.url) as response:
                response.raise_for_status()
                with partial.open("wb") as output:
                    async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                        _progress[model.id] += len(chunk)
                        if _progress[model.id] > model.size:
                            raise ValueError("Download exceeds expected model size")
                        digest.update(chunk)
                        output.write(chunk)
        if _progress[model.id] != model.size or digest.hexdigest() != model.sha256:
            raise ValueError("Model download failed size or SHA-256 verification")
        os.replace(partial, dest)
    except (httpx.HTTPError, OSError, ValueError) as e:
        log.warning("model download %s failed: %s", model.id, e)
        _errors[model.id] = str(e)
    finally:
        partial.unlink(missing_ok=True)


def start(model_id: str) -> None:
    model = CATALOG[model_id]
    if (task := _tasks.get(model_id)) and not task.done():
        raise ValueError("Download already in progress")
    if _path(model).exists():
        raise ValueError("Model file already exists; remove it before downloading again")
    _errors.pop(model_id, None)
    _progress[model_id] = 0
    _tasks[model_id] = asyncio.create_task(_download(model))


def remove(model_id: str) -> None:
    model = CATALOG[model_id]
    if (task := _tasks.get(model_id)) and not task.done():
        raise ValueError("Wait for the download to finish before removing the model")
    if not _path(model).exists():
        raise ValueError("Model file is not installed")
    _path(model).unlink(missing_ok=True)
    _errors.pop(model_id, None)
    _progress.pop(model_id, None)
