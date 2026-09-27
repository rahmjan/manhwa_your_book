import asyncio
import hashlib

import httpx

from app import config, model_downloads


def test_download_verifies_file_and_removes_it(monkeypatch, tmp_path):
    content = b"model contents"
    model = model_downloads.Model(
        id="tiny", label="Tiny", filename="tiny.safetensors",
        url="https://example.test/tiny", size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    monkeypatch.setattr(config, "COMFY_HOME", tmp_path)
    monkeypatch.setattr(model_downloads, "CATALOG", {"tiny": model})
    monkeypatch.setattr(model_downloads, "_tasks", {})
    monkeypatch.setattr(model_downloads, "_errors", {})
    monkeypatch.setattr(model_downloads, "_progress", {})
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    monkeypatch.setattr(model_downloads.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=transport, **kwargs))

    async def drive():
        model_downloads.start("tiny")
        await model_downloads._tasks["tiny"]
        assert model_downloads.list_models()[0]["installed"]
        assert model_downloads._path(model).read_bytes() == content
        model_downloads.remove("tiny")
        assert not model_downloads._path(model).exists()

    asyncio.run(drive())


def test_bad_download_is_not_installed(monkeypatch, tmp_path):
    model = model_downloads.Model(
        id="tiny", label="Tiny", filename="tiny.safetensors",
        url="https://example.test/tiny", size=3, sha256=hashlib.sha256(b"good").hexdigest(),
    )
    monkeypatch.setattr(config, "COMFY_HOME", tmp_path)
    monkeypatch.setattr(model_downloads, "CATALOG", {"tiny": model})
    monkeypatch.setattr(model_downloads, "_tasks", {})
    monkeypatch.setattr(model_downloads, "_errors", {})
    monkeypatch.setattr(model_downloads, "_progress", {})
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"bad"))
    monkeypatch.setattr(model_downloads.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=transport, **kwargs))

    async def drive():
        model_downloads.start("tiny")
        await model_downloads._tasks["tiny"]
        assert not model_downloads.list_models()[0]["installed"]
        assert model_downloads.list_models()[0]["error"]
        assert not model_downloads._path(model).with_name("tiny.safetensors.part").exists()

    asyncio.run(drive())
