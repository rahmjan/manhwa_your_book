"""Structured JSON from Claude CLI, ComfyUI or Ollama."""

import json
import logging
import re

from . import claude_cli, comfy, ollama, settings

log = logging.getLogger(__name__)


# Sampling temperature for local models when the answer must stick to the text (notes, bible, looks).
# The Claude CLI has no temperature option.
FACTUAL = 0.2


class ModelOutputError(RuntimeError):
    """A local text model returned an unusable JSON response."""


async def ask_json(system: str, prompt: str, schema: dict, temperature: float | None = None) -> dict:
    """`temperature` applies to local models only; None keeps the model's default."""
    model = settings.get("text_model")
    if model == settings.CLAUDE:
        return await claude_cli.ask_json(system, prompt, schema, model=settings.get("claude_model"),
                                         effort=settings.get("claude_effort"))
    # Local models never see the schema's field descriptions (Ollama's `format` only constrains
    # the tokens, ComfyUI has no constraint at all), so show an annotated example instead.
    system = (f"{system}\n\nReply with ONE JSON object and nothing else (no prose, no code fences). "
              f"Use exactly this structure, replacing each <...> with real content:\n"
              f"{json.dumps(_skeleton(schema), indent=1)}")
    if model.startswith(settings.OLLAMA_PREFIX):
        text = await ollama.generate_text(model[len(settings.OLLAMA_PREFIX):], system, prompt, schema,
                                          temperature=temperature)
    else:
        text = await comfy.generate_text(model, system, prompt,
                                         temperature=0.4 if temperature is None else temperature)
    log.info("%s: %d chars", model, len(text))
    return _parse(text, schema)


def _skeleton(schema: dict):
    """An example value for a JSON schema: {"name": "<string: description>", "tags": [...]}."""
    kind = schema.get("type")
    kind = next((k for k in kind if k != "null"), "string") if isinstance(kind, list) else kind
    if kind == "object" or "properties" in schema:
        return {k: _skeleton(v) for k, v in schema.get("properties", {}).items()}
    if kind == "array":
        return [_skeleton(schema.get("items", {}))]
    hint = " | ".join(schema["enum"]) if "enum" in schema else schema.get("description", "")
    return f"<{kind or 'string'}{': ' + hint if hint else ''}>"


def _parse(text: str, schema: dict) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ModelOutputError(f"no JSON in model output: {text[:300]}")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise ModelOutputError(f"invalid JSON from model ({e}): {text[:300]}") from e
    if "properties" in data and isinstance(data["properties"], dict) and "properties" not in schema.get("properties", {}):
        data = data["properties"]  # the model echoed the schema's shape around its answer
    if missing := [k for k in schema.get("required", []) if k not in data]:
        raise ModelOutputError(f"model output lacks {missing}")
    return data
