import os
import tempfile

# Must run before any app module reads config.
os.environ["MANHWA_DATA"] = tempfile.mkdtemp(prefix="manhwa_test_")

import pytest  # noqa: E402

from app import settings  # noqa: E402


@pytest.fixture(autouse=True)
def _no_design_model(monkeypatch):
    """Places and things are drawn with the checkpoint unless a test picks a design model; the
    automatic choice would ask the ComfyUI that happens to be running."""
    monkeypatch.setitem(settings._settings, "design_model", "")
