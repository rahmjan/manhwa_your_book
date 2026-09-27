import asyncio
import json

from app import claude_cli


def test_effort_flag_is_optional(monkeypatch):
    commands = []

    class Process:
        returncode = 0

        async def communicate(self, prompt):
            assert prompt == b"prompt"
            return json.dumps({"structured_output": {"ok": True}}).encode(), b""

    async def spawn(*cmd, **kwargs):
        commands.append(cmd)
        return Process()

    monkeypatch.setattr(claude_cli.asyncio, "create_subprocess_exec", spawn)
    assert asyncio.run(claude_cli.ask_json("system", "prompt", {}, model="sonnet")) == {"ok": True}
    assert asyncio.run(claude_cli.ask_json("system", "prompt", {}, model="sonnet", effort="high")) == {"ok": True}
    assert "--effort" not in commands[0]
    assert commands[1][-2:] == ("--effort", "high")
