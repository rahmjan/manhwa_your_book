"""Call Claude through the Claude Code CLI in headless mode.

Uses whatever account `claude` is logged into (Pro/Max subscription), so no
API key is needed. Output is constrained with --json-schema.
"""

import asyncio
import json
import logging
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

PROMPTS = Path(__file__).parent / "prompts"


class ClaudeError(RuntimeError):
    pass


class ClaudeUnavailable(ClaudeError):
    """Not logged in or usage limit hit; pause all Claude calls for a while."""


def load_prompt(name: str) -> str:
    return (PROMPTS / name).read_text()


def _extract(payload: dict) -> dict:
    if payload.get("is_error"):
        msg = str(payload.get("result", "unknown error"))
        if any(k in msg.lower() for k in ("limit", "authenticate", "login", "oauth")):
            raise ClaudeUnavailable(msg)
        raise ClaudeError(msg)
    if isinstance(payload.get("structured_output"), dict):
        return payload["structured_output"]
    result = payload.get("result", "")
    # Fall back to the first {...} block in the text result.
    start, end = result.find("{"), result.rfind("}")
    if start == -1 or end == -1:
        raise ClaudeError(f"no JSON in result: {result[:300]}")
    return json.loads(result[start : end + 1])


async def ask_json(
    system: str, prompt: str, schema: dict, model: str | None = None,
    effort: str = "default",
) -> dict:
    cmd = [
        config.CLAUDE_BIN,
        "-p",
        "--output-format", "json",
        "--model", model or config.CLAUDE_MODEL,
        "--tools", "",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--setting-sources", "",
        "--system-prompt", system,
        "--json-schema", json.dumps(schema),
    ]
    if effort != "default":
        cmd.extend(("--effort", effort))
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd="/tmp",
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(prompt.encode()), timeout=config.CLAUDE_TIMEOUT
        )
    except TimeoutError:
        proc.kill()
        raise ClaudeError("claude CLI timed out")
    except asyncio.CancelledError:  # lane stopped from the UI
        proc.kill()
        raise
    if not out.strip():
        raise ClaudeError(f"claude CLI failed ({proc.returncode}): {err.decode()[:500]}")
    payload = json.loads(out)
    log.info(
        "claude %s: %.1fs, %s turns",
        model or config.CLAUDE_MODEL,
        payload.get("duration_ms", 0) / 1000,
        payload.get("num_turns"),
    )
    return _extract(payload)
