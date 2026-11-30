"""Shared test setup: no network, no model downloads."""

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def _offline_embeddings(monkeypatch):
    # deterministic fake embedder instead of the local ONNX model (tests stay fast and offline)
    monkeypatch.setattr(get_settings(), "embed_provider", "fake")
