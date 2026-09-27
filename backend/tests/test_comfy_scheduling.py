import asyncio

import httpx
import pytest

from app import comfy


def test_text_waits_for_drawing_and_switches_models(monkeypatch):
    events = []
    image_started = asyncio.Event()
    finish_image = asyncio.Event()

    async def unload(_client):
        events.append("unload")

    async def run(_client, _workflow, unit):
        events.append(unit)
        if unit == "steps":
            image_started.set()
            await finish_image.wait()
        return {"outputs": {}}

    monkeypatch.setattr(comfy, "_unload", unload)
    monkeypatch.setattr(comfy, "_run", run)
    monkeypatch.setattr(comfy, "_loaded_mode", None)

    async def drive():
        image = asyncio.create_task(comfy._execute(None, {}, "steps", "image"))
        await image_started.wait()
        text = asyncio.create_task(comfy._execute(None, {}, "tokens", "text:qwen"))
        await asyncio.sleep(0)
        assert events == ["unload", "steps"]
        finish_image.set()
        await asyncio.gather(image, text)
        assert events == ["unload", "steps", "unload", "tokens"]
        await comfy._execute(None, {}, "tokens", "text:qwen")
        assert events[-1] == "tokens" and events.count("unload") == 2
        await comfy._execute(None, {}, "steps", "image")
        assert events[-2:] == ["unload", "steps"]

    asyncio.run(drive())


def test_failed_job_unloads_on_next_attempt(monkeypatch):
    events = []

    async def unload(_client):
        events.append("unload")

    async def run(_client, _workflow, _unit):
        events.append("run")
        if events.count("run") == 1:
            raise RuntimeError("out of memory")
        return {"outputs": {}}

    monkeypatch.setattr(comfy, "_unload", unload)
    monkeypatch.setattr(comfy, "_run", run)
    monkeypatch.setattr(comfy, "_loaded_mode", None)

    async def drive():
        with pytest.raises(RuntimeError, match="out of memory"):
            await comfy._execute(None, {}, "tokens", "text:qwen")
        await comfy._execute(None, {}, "tokens", "text:qwen")
        assert events == ["unload", "run", "unload", "run"]

    asyncio.run(drive())


def test_cancelled_drawing_finishes_before_text_starts(monkeypatch):
    events = []
    image_started = asyncio.Event()
    interrupted = asyncio.Event()
    image_stopped = asyncio.Event()
    original_client = httpx.AsyncClient

    def respond(request):
        path = request.url.path
        if path == "/prompt":
            mode = "image" if not image_started.is_set() else "text"
            events.append(mode)
            if mode == "image":
                image_started.set()
            return httpx.Response(200, json={"prompt_id": mode})
        if path == "/history/image":
            return httpx.Response(200, json={})
        if path == "/history/text":
            return httpx.Response(200, json={"text": {"outputs": {"1": {"text": ["done"]}}}})
        if path == "/queue":
            return httpx.Response(200, json={
                "queue_running": [] if image_stopped.is_set() else [[0, "image"]],
                "queue_pending": [],
            })
        if path == "/interrupt":
            interrupted.set()
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(respond)

    def client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_client(*args, **kwargs)

    monkeypatch.setattr(comfy.httpx, "AsyncClient", client)
    monkeypatch.setattr(comfy, "_gpu_lock", asyncio.Lock())
    monkeypatch.setattr(comfy, "_loaded_mode", None)
    monkeypatch.setattr(comfy, "_interrupted_prompt", None)

    async def drive():
        async with client(base_url="http://comfy") as c:
            image = asyncio.create_task(comfy._execute(c, {}, "steps", "image"))
            await image_started.wait()
            image.cancel()
            await interrupted.wait()
            text = asyncio.create_task(comfy._execute(c, {}, "tokens", "text:qwen"))
            await asyncio.sleep(0.3)
            assert events == ["image"]
            image_stopped.set()
            with pytest.raises(asyncio.CancelledError):
                await image
            await text
            assert events == ["image", "text"]
            assert comfy._interrupted_prompt is None

    asyncio.run(drive())


def test_cancel_during_submission_cancels_accepted_prompt(monkeypatch):
    submitting = asyncio.Event()
    accept = asyncio.Event()
    cancelled = []

    class Client:
        async def post(self, path, json):
            assert path == "/prompt"
            submitting.set()
            await accept.wait()
            return httpx.Response(200, json={"prompt_id": "image"},
                                  request=httpx.Request("POST", "http://comfy/prompt"))

    async def cancel(prompt_id):
        cancelled.append(prompt_id)

    monkeypatch.setattr(comfy, "cancel", cancel)

    async def drive():
        task = asyncio.create_task(comfy._run(Client(), {}, "steps"))
        await submitting.wait()
        task.cancel()
        accept.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled == ["image"]

    asyncio.run(drive())


def test_workflow_uses_selected_image_checkpoint(monkeypatch):
    from app import settings

    monkeypatch.setitem(settings._settings, "image_model", "selected.safetensors")
    workflow = comfy.build_workflow(comfy.Job(positive="p", negative="n", width=512, height=512), {})
    assert workflow["1"]["inputs"]["ckpt_name"] == "selected.safetensors"
