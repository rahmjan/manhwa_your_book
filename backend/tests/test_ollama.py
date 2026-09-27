import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from app import comfy, llm, ollama, pipeline, schemas, settings
from app.main import app
from app.models import Chapter, Series


def test_list_and_pull_models(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b"}]})
        assert json.loads(request.content)["model"] == "qwen3.5:2b"
        return httpx.Response(200, text='{"status":"pulling manifest"}\n'
                              '{"status":"downloading", "completed":5, "total":10}\n'
                              '{"status":"success"}\n')

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(ollama.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=transport, **kwargs))
    monkeypatch.setattr(ollama, "_tasks", {})
    monkeypatch.setattr(ollama, "_progress", {})
    monkeypatch.setattr(ollama, "_errors", {})

    async def drive():
        assert (await ollama.catalog())["installed"] == ["qwen3.5:4b"]
        ollama.start_pull("qwen3.5:2b")
        with pytest.raises(ValueError, match="already in progress"):
            ollama.start_pull("qwen3.5:2b")
        await ollama._tasks["qwen3.5:2b"]
        entry = next(m for m in (await ollama.catalog())["catalog"] if m["name"] == "qwen3.5:2b")
        assert entry["status"] == "success"
        assert entry["error"] is None
        assert not entry["downloading"]

    asyncio.run(drive())
    assert [r.url.path for r in requests] == ["/api/tags", "/api/pull", "/api/tags"]


def test_pull_builds_text_only_variant_without_vision_projector(monkeypatch):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path == "/api/pull":
            assert body["model"] == "hf.co/unsloth/Qwen3.5-9B-GGUF:IQ4_XS"
            return httpx.Response(200, text='{"status":"success"}\n')
        if request.url.path == "/api/show" and body["model"].startswith("hf.co/"):
            return httpx.Response(200, json={"modelfile": "# comment\n"
                                             "FROM /blobs/sha256-weights\nFROM /blobs/sha256-projector\n"
                                             "TEMPLATE {{ .Prompt }}\n"})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "thinking"]})
        return httpx.Response(200, json={"status": "success"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(ollama, "_tasks", {})
    monkeypatch.setattr(ollama, "_progress", {})
    monkeypatch.setattr(ollama, "_errors", {})

    async def drive():
        ollama.start_pull("qwen3.5-9b-text:iq4_xs")
        await ollama._tasks["qwen3.5-9b-text:iq4_xs"]

    asyncio.run(drive())
    assert ollama._errors == {}
    assert ollama._progress["qwen3.5-9b-text:iq4_xs"]["status"] == "success"
    assert ("/api/create", {"model": "qwen3.5-9b-text:iq4_xs",
                            "files": {"model.gguf": "sha256:weights"}, "stream": False}) in requests

def test_pull_failure_visible(monkeypatch):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text='{"error":"no space"}\n')), **kwargs))
    monkeypatch.setattr(ollama, "_tasks", {})
    monkeypatch.setattr(ollama, "_progress", {})
    monkeypatch.setattr(ollama, "_errors", {})

    async def drive():
        ollama.start_pull("qwen3.5:2b")
        await ollama._tasks["qwen3.5:2b"]
        assert ollama._errors["qwen3.5:2b"] == "no space"

    asyncio.run(drive())


def test_generation_routes_through_ollama_and_unloads_comfy(monkeypatch):
    events = []
    bible = {"title": "Test", "style": {"description": "Color", "positive_prefix": "vivid",
                                      "negative": "blur"}, "characters": [], "locations": []}

    @asynccontextmanager
    async def exclusive():
        events.append("unload comfy")
        yield
        events.append("release gpu")

    def respond(request):
        assert request.url.path == "/api/chat"
        assert ollama.live_output == {"model": "qwen3.5:2b", "thinking_chars": 0, "output_chars": 0}
        payload = json.loads(request.content)
        assert payload["model"] == "qwen3.5:2b"
        assert payload["format"] == schemas.BIBLE
        assert payload["think"] is True
        assert payload["keep_alive"] == 0
        events.append("generate")
        reply = json.dumps(bible)
        midpoint = len(reply) // 2
        return httpx.Response(200, text="\n".join([
            json.dumps({"message": {"content": reply[:midpoint]}}),
            json.dumps({"message": {"content": reply[midpoint:]}, "done": True,
                        "prompt_eval_count": 200, "prompt_eval_duration": 2_000_000_000,
                        "eval_count": 100, "eval_duration": 5_000_000_000,
                        "load_duration": 1_000_000_000, "total_duration": 8_000_000_000}),
        ]) + "\n")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(ollama.comfy, "other_gpu", exclusive)
    monkeypatch.setattr(ollama, "live_output", None)
    monkeypatch.setattr(ollama, "last_response", None)
    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": "ollama:qwen3.5:2b"})

    async def drive():
        return await llm.ask_json("system", "prompt", schemas.BIBLE)

    assert asyncio.run(drive()) == bible
    assert events == ["unload comfy", "generate", "release gpu"]
    assert ollama.live_output is None
    status = TestClient(app).get("/api/status").json()
    assert status["ollama_live"] is None
    assert status["ollama_last"]["model"] == "qwen3.5:2b"
    assert status["ollama_last"]["prompt_eval_count"] == 200
    assert status["ollama_last"]["eval_count"] == 100
    assert status["ollama_last"]["eval_duration"] == 5_000_000_000


def test_failed_ollama_response_clears_live_output(monkeypatch):
    @asynccontextmanager
    async def exclusive():
        yield

    real_client = httpx.AsyncClient
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text='{"error":"model failed"}\n')),
        **kwargs))
    monkeypatch.setattr(ollama.comfy, "other_gpu", exclusive)
    monkeypatch.setattr(ollama, "live_output", None)
    monkeypatch.setattr(ollama, "last_response", None)

    with pytest.raises(RuntimeError, match="model failed"):
        asyncio.run(ollama.generate_text("qwen3.5:2b", "sys", "prompt", schemas.BIBLE))
    assert ollama.live_output is None
    assert ollama.last_response is None


def test_ollama_length_limit_is_reported_before_json_parsing(monkeypatch):
    @asynccontextmanager
    async def exclusive():
        yield

    real_client = httpx.AsyncClient
    response = {"message": {"content": '{"chapter_title":"Unfinished'}, "done": True,
                "done_reason": "length", "eval_count": 4096}
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=json.dumps(response) + "\n")),
        **kwargs))
    monkeypatch.setattr(ollama.comfy, "other_gpu", exclusive)
    monkeypatch.setattr(ollama, "live_output", None)
    monkeypatch.setattr(ollama, "last_response", None)

    with pytest.raises(RuntimeError, match="output/context limit after 4096 tokens"):
        asyncio.run(ollama.generate_text("qwen3.5:4b", "sys", "prompt", schemas.SCRIPT))
    assert ollama.live_output is None
    assert ollama.last_response["done_reason"] == "length"
    assert ollama.last_response["eval_count"] == 4096


def test_local_json_error_is_not_labeled_claude():
    with pytest.raises(llm.ModelOutputError, match="invalid JSON"):
        llm._parse('{"panels": [{"action": "unfinished"}', schemas.SCRIPT)


def test_ollama_script_uses_four_ordered_batches_and_compact_context(monkeypatch):
    calls = []
    plan = {
        "chapter_title": "Chapter 4", "summary": "A journey",
        "bible_update": {"new_characters": [], "new_looks": [], "new_locations": []},
        "beats": ["A", "B", "C", "D"],
    }

    async def fake_ask(system, prompt, schema, temperature=None):
        calls.append((prompt, schema))
        if schema is schemas.SCRIPT_PLAN:
            return dict(plan)
        assert schema is schemas.PANEL_BATCH
        batch_number = len(calls) - 1
        return {"panels": [{"action": f"{batch_number}.{i}", "cast": [], "bubbles": []}
                           for i in range(6)]}

    monkeypatch.setattr(llm, "ask_json", fake_ask)
    text = " ".join(f"word{i}" for i in range(400))
    series = Series(title="Example", start_url="http://example.test/1", bible={"characters": []})
    chapter = Chapter(series_id=1, number=4, title="Chapter 4", text=text)
    before = [Chapter(series_id=1, number=3, title="Previous", text="X" * 10000)]
    after = [Chapter(series_id=1, number=5, title="Next", text="Y" * 10000)]

    result = asyncio.run(pipeline._ollama_script(series, chapter, before, after))
    assert len(result["panels"]) == 24
    assert [p["action"] for p in result["panels"][::6]] == ["1.0", "2.0", "3.0", "4.0"]
    assert "beats" not in result
    assert len(calls) == 5
    assert "X" * 1001 not in calls[0][0]
    assert "Y" * 1001 not in calls[0][0]
    for index in range(1, 5):
        assert f"Batch {index}/4" in calls[index][0]
        assert f"word{(index - 1) * 100}" in calls[index][0]
        assert f"word{index * 100 - 1}" in calls[index][0]
        if index < 4:
            assert f"word{index * 100}" not in calls[index][0]


def test_ollama_can_start_if_comfy_went_offline(monkeypatch):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(comfy, "_loaded_mode", "text:old.safetensors")

    def offline(_):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(comfy.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(offline), **kwargs))

    async def drive():
        async with comfy.other_gpu():
            assert comfy._loaded_mode is None

    asyncio.run(drive())


def test_ollama_unloads_previous_comfy_model(monkeypatch):
    real_client = httpx.AsyncClient
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(200)

    monkeypatch.setattr(comfy, "_loaded_mode", "image:checkpoint.safetensors")
    monkeypatch.setattr(comfy.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))

    async def drive():
        async with comfy.other_gpu():
            assert comfy._loaded_mode is None

    asyncio.run(drive())
    assert requests == ["/free"]


def test_ollama_unloads_comfy_even_after_backend_restart(monkeypatch):
    """ComfyUI may still hold models loaded before the backend restarted."""
    real_client = httpx.AsyncClient
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(200)

    monkeypatch.setattr(comfy, "_loaded_mode", None)
    monkeypatch.setattr(comfy.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))

    async def drive():
        async with comfy.other_gpu():
            pass

    asyncio.run(drive())
    assert requests == ["/free"]

def test_model_api_validates_ollama_selection_and_download(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "_settings", {**settings._settings})

    async def installed():
        return ["qwen3.5:4b"]

    monkeypatch.setattr(ollama, "models", installed)
    pulled = []
    monkeypatch.setattr(ollama, "start_pull", pulled.append)
    client = TestClient(app)
    assert client.put("/api/text-model", json={"text_model": "ollama:qwen3.5:2b"}).status_code == 400
    assert client.put("/api/text-model", json={"text_model": "ollama:qwen3.5:4b"}).status_code == 200
    assert client.get("/api/status").json()["text_model"] == "ollama:qwen3.5:4b"
    assert client.post("/api/ollama/models/not-in-catalog/download").status_code == 404
    assert client.post("/api/ollama/models/qwen3.5:4b/download").status_code == 409
    assert client.post("/api/ollama/models/qwen3.5:2b/download").status_code == 202
    assert pulled == ["qwen3.5:2b"]


def test_model_api_reports_ollama_outage(monkeypatch):
    async def unavailable():
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(ollama, "models", unavailable)
    client = TestClient(app)
    assert client.put("/api/text-model", json={"text_model": "ollama:qwen3.5:2b"}).status_code == 503
    assert client.post("/api/ollama/models/qwen3.5:2b/download").status_code == 503


def _fake_ollama(monkeypatch, respond):
    @asynccontextmanager
    async def exclusive():
        yield

    real_client = httpx.AsyncClient
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(ollama.comfy, "other_gpu", exclusive)
    monkeypatch.setattr(ollama, "live_output", None)
    monkeypatch.setattr(ollama, "last_response", None)


def test_oversized_prompt_is_rejected_before_ollama(monkeypatch):
    _fake_ollama(monkeypatch, lambda _: pytest.fail("Ollama must not be called"))
    monkeypatch.setattr(ollama.config, "OLLAMA_CONTEXT", 8192)
    monkeypatch.setattr(ollama.config, "OLLAMA_OUTPUT_RESERVE", 2048)
    with pytest.raises(RuntimeError, match="raise MANHWA_OLLAMA_CONTEXT"):
        asyncio.run(ollama.generate_text("qwen3.5:4b", "sys", "x" * 30000, schemas.BIBLE))


def test_truncated_prompt_is_reported(monkeypatch):
    response = {"message": {"content": "{}"}, "done": True, "done_reason": "stop",
                "prompt_eval_count": 1026, "eval_count": 2}
    _fake_ollama(monkeypatch, lambda _: httpx.Response(200, text=json.dumps(response) + "\n"))
    monkeypatch.setattr(ollama.config, "OLLAMA_CONTEXT", 1024)
    monkeypatch.setattr(ollama.config, "OLLAMA_OUTPUT_RESERVE", 0)
    with pytest.raises(RuntimeError, match="start was cut off"):
        asyncio.run(ollama.generate_text("qwen3.5:4b", "sys", "prompt", schemas.BIBLE))


def test_ollama_sees_annotated_schema_example(monkeypatch):
    systems = []

    async def fake_generate(name, system, prompt, schema, temperature=None):
        systems.append(system)
        return json.dumps({"title": "T", "style": {}, "characters": [], "locations": []})

    monkeypatch.setattr(ollama, "generate_text", fake_generate)
    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": "ollama:qwen3.5:4b"})
    asyncio.run(llm.ask_json("system", "prompt", schemas.BIBLE))
    assert "e.g. leylin_v1" in systems[0]
    assert "FIXED physical traits" in systems[0]


def test_ollama_bible_is_designed_from_per_chapter_notes(monkeypatch):
    calls = []

    async def fake_ask(system, prompt, schema, temperature=None):
        calls.append((system, prompt, schema))
        if schema is schemas.CHAPTER_NOTES:
            return {"characters": [], "locations": [], "terms": [], "tone": f"note-{len(calls)}"}
        return {"title": "T", "style": {}, "characters": [], "locations": []}

    chapters = [Chapter(series_id=1, number=n, title=f"C{n}", text=f"text{n}") for n in range(1, 4)]
    monkeypatch.setattr(llm, "ask_json", fake_ask)
    monkeypatch.setattr(pipeline, "bible_chapters", lambda session, series_id: chapters)
    monkeypatch.setattr(pipeline, "_touch", lambda session, row: None)
    series = Series(id=1, title="Example", start_url="http://example.test/1", description="blurb")
    progress = []

    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": "ollama:qwen3.5:4b"})
    asyncio.run(pipeline.build_bible(None, series, progress.append))
    assert [c[2] for c in calls] == [schemas.CHAPTER_NOTES] * 3 + [schemas.BIBLE]
    assert [f"text{n}" in calls[n - 1][1] for n in (1, 2, 3)] == [True] * 3
    system, prompt, _ = calls[3]
    assert "notes taken from each chapter" in system
    assert "blurb" in prompt and "note-1" in prompt and "note-3" in prompt
    assert "text1" not in prompt
    assert progress[0] == "series bible: notes on ch1/3"
    assert "note-3" in pipeline.bible_notes_path(1).read_text()

    calls.clear()
    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": settings.CLAUDE})
    asyncio.run(pipeline.build_bible(None, series))
    assert len(calls) == 1 and "text3" in calls[0][1]


def test_ollama_model_can_be_removed_unless_in_use(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": "ollama:qwen3.5:4b"})
    monkeypatch.setattr(ollama, "_tasks", {})
    monkeypatch.setattr(ollama, "live_output", None)

    async def installed():
        return ["qwen3.5:4b", "qwen3.5:9b", "llama3:8b"]

    deleted = []

    async def delete(name):
        deleted.append(name)

    monkeypatch.setattr(ollama, "models", installed)
    monkeypatch.setattr(ollama, "delete", delete)
    client = TestClient(app)
    assert client.delete("/api/ollama/models/qwen3.5:4b").status_code == 409  # selected
    assert client.delete("/api/ollama/models/qwen3.5:2b").status_code == 404  # not installed
    assert client.delete("/api/ollama/models/qwen3.5:9b").status_code == 200
    assert client.delete("/api/ollama/models/llama3:8b").status_code == 200  # outside the catalog too
    assert deleted == ["qwen3.5:9b", "llama3:8b"]


def test_ollama_delete_calls_the_api(monkeypatch):
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(ollama.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    asyncio.run(ollama.delete("qwen3.5:9b"))
    assert requests == [("DELETE", "/api/delete", {"model": "qwen3.5:9b"})]


def test_installed_name_ignores_case_and_notes_describe_models():
    installed = ["qwen3.5-9b-text:IQ4_XS", "hf.co/unsloth/Qwen3.5-9B-GGUF:IQ4_XS"]
    assert ollama.installed_name("qwen3.5-9b-text:iq4_xs", installed) == "qwen3.5-9b-text:IQ4_XS"
    assert ollama.installed_name("qwen3.5:9b", installed) is None
    assert "qwen3.5-9b-text:iq4_xs was built from it" in ollama._note({"name": installed[1]})
    assert ollama._note({"name": installed[0], "size": 5_168_653_803,
                         "details": {"parameter_size": "9.0B", "quantization_level": "IQ4_XS"}}) \
        == "9.0B · IQ4_XS · 5.2 GB"
