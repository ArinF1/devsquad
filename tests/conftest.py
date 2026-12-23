"""Offline tests must never inherit a user's live provider selection."""

import os

import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in os.environ.copy():
        if name.upper().startswith("DEVSQUAD_"):
            monkeypatch.delenv(name)
