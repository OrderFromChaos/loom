"""Test the HTTP server over a loopback socket. Each test gets a throwaway config and data directory.

Run from the project root:

    $ uv run pytest tests/test_server.py
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path

import pytest


_DEMO_ONLY = """timezone = "America/Los_Angeles"
data_root = "data"
horizon_days = 14

[scheduler]
min_chunk_minutes = 25
max_chunk_minutes = 90
stale_grace_minutes = 30

[web]
port = 8321
day_start = "08:00"
day_end = "22:00"
scroll_start = "08:00"

[areas.demo]
windows = ["Mon-Sun 09:00-21:00"]
color = "#8957e5"
"""


@pytest.fixture(name='server_port')
def startScratchServer(tmp_path: Path) -> Iterator[int]:
    """Start `loom serve` on a free loopback port in tmp_path, and stop the server after the test."""
    (tmp_path / 'loom.toml').write_text(_DEMO_ONLY, encoding='utf-8')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]

    with (tmp_path / 'server.log').open('w', encoding='utf-8') as log:
        command = [sys.executable, '-m', 'loom', 'serve', '--area', 'demo', '--port', str(port)]
        process = subprocess.Popen(command, cwd=tmp_path, stdout=log, stderr=log)
        try:
            _waitForListener(port)
            yield port
        finally:
            process.terminate()
            process.wait(timeout=10)


def _waitForListener(port: int) -> None:
    LISTEN_DEADLINE_SECONDS = 10
    RETRY_SECONDS = 0.05
    deadline = time.monotonic() + LISTEN_DEADLINE_SECONDS
    while time.monotonic() < deadline:
        try:
            socket.create_connection(('127.0.0.1', port), timeout=1).close()
            return
        except ConnectionRefusedError:
            time.sleep(RETRY_SECONDS)

    raise TimeoutError(f'loom serve did not listen on port {port} within {LISTEN_DEADLINE_SECONDS} s')


def testAnIdleConnectionDoesNotDelayAnotherRequest(server_port: int) -> None:
    """A connection without a request stays open, and a request on a second connection is answered within 2 s."""
    ANSWER_SECONDS = 2
    with socket.create_connection(('127.0.0.1', server_port)):
        start = time.monotonic()
        url = f'http://127.0.0.1:{server_port}/static/style.css'
        with urllib.request.urlopen(url, timeout=ANSWER_SECONDS + 3) as response:
            assert response.status == HTTPStatus.OK
        assert time.monotonic() - start < ANSWER_SECONDS
