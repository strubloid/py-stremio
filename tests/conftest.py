"""pytest configuration — disables rate limiter delays and real HTTP calls during tests."""
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("PY_STREMIO_RATE_LIMIT", "0")

# Mock preflight discovery globally to avoid real HTTP requests in unit tests
from py_stremio.components.addons import addon_search_service as _ass

_ass.preflight_discover_working_addons = MagicMock(return_value=[])


@pytest.fixture(autouse=True)
def isolate_personal_stremio_imports(monkeypatch, tmp_path):
    from py_stremio.components.addons import factory

    monkeypatch.setenv("PY_STREMIO_REPORT_DIR", str(tmp_path / "report"))
    monkeypatch.setattr(factory, "stremio_imports_path", lambda: Path("/__py_stremio_test_stremio_imports__"))
