"""Local Ollama model discovery, downloads and text generation."""

import asyncio
import json
import logging
import time

import httpx

from . import comfy, config

log = logging.getLogger(__name__)

# name -> note shown in the UI
CATALOG = {
    "qwen3.5:2b": "",
    "qwen3.5:4b": "",
    "qwen3.5:9b": "Q4_K_M, best quality; on 8 GB cards part of it runs on the CPU",
    "qwen3.5-9b-text:iq4_xs":
        "9b at IQ4_XS without the vision part (~5 GB, from Hugging Face): nearly Q4_K_M quality, "
        "fits entirely in 8 GB of VRAM",
}
# Text-only variants: built from the source's weights, leaving out its vision projector (~0.9 GB of VRAM).
TEXT_ONLY = {"qwen3.5-9b-text:iq4_xs": "hf.co/unsloth/Qwen3.5-9B-GGUF:IQ4_XS"}
_tasks: dict[str, asyncio.Task] = {}
_progress: dict[str, dict] = {}
_errors: dict[str, str] = {}
live_output: dict | None = None
last_response: dict | None = None

_METRICS = ("prompt_eval_count", "eval_count", "prompt_eval_duration",
            "eval_duration", "load_duration", "total_duration")


async def _tags() -> list[dict]:
    async with httpx.AsyncClient(base_url=config.OLLAMA_URL, timeout=10) as client:
        response = await client.get("/api/tags")
        response.raise_for_status()
        return response.json()["models"]


async def models() -> list[str]:
    return [item["name"] for item in await _tags()]


def installed_name(name: str, installed: list[str]) -> str | None:
    """Ollama may report a tag in different case than it was requested (iq4_xs -> IQ4_XS)."""
    return next((m for m in installed if m.lower() == name.lower()), None)


def _note(item: dict) -> str:
    for text_only, source in TEXT_ONLY.items():
        if item["name"].lower() == source.lower():
            return (f"Full download including the vision part; {text_only} was built from it. "
                    "Removing it frees only the vision part (~0.9 GB), as both share the language weights")
    details = item.get("details") or {}
    parts = [details.get("parameter_size"), details.get("quantization_level")]
    if item.get("size"):
        parts.append(f"{item['size'] / 1e9:.1f} GB")
    return " · ".join(p for p in parts if p and p != "unknown")


async def catalog() -> dict:
    tags = await _tags()
    installed = [item["name"] for item in tags]
    return {
        "installed": installed,
        "notes": {item["name"]: _note(item) for item in tags},
        "catalog": [{
            "name": name,
            "note": note,
            "installed_as": installed_name(name, installed),
            "downloading": bool((task := _tasks.get(name)) and not task.done()),
            "completed": _progress.get(name, {}).get("completed", 0),
            "total": _progress.get(name, {}).get("total", 0),
            "status": _progress.get(name, {}).get("status", ""),
            "error": _errors.get(name),
        } for name, note in CATALOG.items()],
    }


async def _create_text_only(client: httpx.AsyncClient, name: str, source: str) -> None:
    response = await client.post("/api/show", json={"model": source})
    response.raise_for_status()
    # The first FROM is the language model; a second one is the vision projector.
    blobs = [line.split()[1] for line in response.json()["modelfile"].splitlines() if line.startswith("FROM ")]
    digest = blobs[0].rsplit("/", 1)[-1].replace("sha256-", "sha256:")
    response = await client.post("/api/create", json={
        "model": name, "files": {"model.gguf": digest}, "stream": False,
    })
    response.raise_for_status()
    if "error" in response.json():
        raise RuntimeError(response.json()["error"])
    response = await client.post("/api/show", json={"model": name})
    response.raise_for_status()
    if "vision" in response.json().get("capabilities", []):
        raise RuntimeError(f"{name} still contains the vision projector")


async def _pull(name: str) -> None:
    source = TEXT_ONLY.get(name, name)
    try:
        async with httpx.AsyncClient(base_url=config.OLLAMA_URL, timeout=httpx.Timeout(30, read=120)) as client:
            async with client.stream("POST", "/api/pull", json={"model": source, "stream": True}) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    if "error" in event:
                        raise RuntimeError(event["error"])
                    _progress[name] = event
            if _progress.get(name, {}).get("status") != "success":
                raise RuntimeError("Ollama download ended without confirmation")
            if source != name:
                _progress[name] = {"status": "creating text-only model"}
                await _create_text_only(client, name, source)
                _progress[name] = {"status": "success"}
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        log.warning("Ollama download %s failed: %s", name, exc)
        _errors[name] = str(exc)


def start_pull(name: str) -> None:
    if name not in CATALOG:
        raise ValueError("model is not in the supported catalog")
    if (task := _tasks.get(name)) and not task.done():
        raise ValueError("Download already in progress")
    _errors.pop(name, None)
    _progress.pop(name, None)
    _tasks[name] = asyncio.create_task(_pull(name))


def _check_prompt_size(system: str, prompt: str) -> None:
    # Ollama drops the start of an oversized prompt without telling us; refuse it up front.
    # ~4 characters per token for English prose.
    estimate = (len(system) + len(prompt)) // 4
    if estimate > config.OLLAMA_CONTEXT - config.OLLAMA_OUTPUT_RESERVE:
        raise RuntimeError(
            f"prompt is ~{estimate} tokens but the Ollama context is {config.OLLAMA_CONTEXT} "
            f"with {config.OLLAMA_OUTPUT_RESERVE} kept for the answer; raise MANHWA_OLLAMA_CONTEXT"
        )


async def delete(name: str) -> None:
    async with httpx.AsyncClient(base_url=config.OLLAMA_URL, timeout=30) as client:
        response = await client.request("DELETE", "/api/delete", json={"model": name})
        response.raise_for_status()
    _progress.pop(name, None)
    _errors.pop(name, None)


async def generate_text(name: str, system: str, prompt: str, schema: dict,
                        temperature: float | None = None) -> str:
    global live_output, last_response
    _check_prompt_size(system, prompt)
    parts: list[str] = []
    final_event = None
    async with comfy.other_gpu():
        live_output = {"model": name, "thinking_chars": 0, "output_chars": 0}
        try:
            async with httpx.AsyncClient(base_url=config.OLLAMA_URL, timeout=httpx.Timeout(30, read=120)) as client:
                try:
                    async with client.stream("POST", "/api/chat", json={
                        "model": name,
                        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                        "format": schema,
                        "think": True,  # reasoning arrives in message.thinking, apart from the JSON
                        "stream": True,
                        "keep_alive": 0,
                        "options": {"num_ctx": config.OLLAMA_CONTEXT,
                                    **({"temperature": temperature} if temperature is not None else {})},
                    }) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if not line:
                                continue
                            event = json.loads(line)
                            if "error" in event:
                                raise RuntimeError(event["error"])
                            message = event.get("message", {})
                            live_output["thinking_chars"] += len(message.get("thinking", ""))
                            content = message.get("content", "")
                            parts.append(content)
                            live_output["output_chars"] += len(content)
                            if event.get("done"):
                                final_event = event
                                break
                except asyncio.CancelledError:
                    # A stopped text lane must not leave Ollama occupying VRAM.
                    response = await client.post("/api/generate", json={
                        "model": name, "keep_alive": 0, "stream": False,
                    })
                    response.raise_for_status()
                    raise
        finally:
            live_output = None
    if final_event is None:
        raise RuntimeError("Ollama generation ended without a final response")
    last_response = {
        "model": name, "finished_at": time.time(), "done_reason": final_event.get("done_reason"),
        **{key: final_event.get(key) for key in _METRICS},
    }
    if final_event.get("done_reason") == "length":
        raise RuntimeError(
            f"Ollama stopped at its output/context limit after {final_event.get('eval_count', '?')} tokens; "
            "the JSON response is incomplete"
        )
    if (final_event.get("prompt_eval_count") or 0) >= config.OLLAMA_CONTEXT - 16:
        raise RuntimeError(
            f"Ollama filled its whole {config.OLLAMA_CONTEXT}-token context with the prompt, so the start "
            "was cut off; raise MANHWA_OLLAMA_CONTEXT"
        )
    return "".join(parts)
