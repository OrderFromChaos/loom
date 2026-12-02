"""Load loom.example.toml as the test config, so a test doesn't read loom.local.toml in the working directory."""

from __future__ import annotations

from pathlib import Path

import pytest

from loom import config


@pytest.fixture(autouse=True, scope='session')
def loadExampleConfig() -> None:
    config.loadConfig(Path(__file__).parents[1] / 'loom.example.toml')
