"""Tests for `loom serve` over a loopback socket.

Run from the project root:

    $ uv run pytest tests/test_server.py
"""

from __future__ import annotations

import http.client
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlencode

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
    (tmp_path / 'loom.local.toml').write_text(_DEMO_ONLY, encoding='utf-8')
    shutil.copytree(Path(__file__).parents[1] / 'data' / 'demo', tmp_path / 'data' / 'demo')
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
    ANSWER_SECONDS = 2
    with socket.create_connection(('127.0.0.1', server_port)):
        start = time.monotonic()
        url = f'http://127.0.0.1:{server_port}/static/style.css'
        with urllib.request.urlopen(url, timeout=ANSWER_SECONDS + 3) as response:
            assert response.status == HTTPStatus.OK
        assert time.monotonic() - start < ANSWER_SECONDS


def testHtmxTickReturnsSwapsOfTheChangedRows(server_port: int) -> None:
    _openGoals(server_port)
    version = _readPageVersion(server_port)
    response = _post(server_port, '/demo/tasks/t_demoscpt/tick', {'version': version}, htmx=True)

    assert response.status == HTTPStatus.OK
    swaps = re.findall(r'hx-swap-oob="([^"]+)"', response.text)
    assert 'delete:#task-t_demoscpt' in swaps
    assert 'delete:#auto-task-t_demoscpt' in swaps
    assert 'innerHTML:#sum-fin-g_shipdemo' in swaps
    assert swaps[-1] == 'true'
    assert len(response.text) < 20_000


def testTickWithoutHtmxRedirects(server_port: int) -> None:
    response = _post(server_port, '/demo/tasks/t_demoscpt/tick', {}, htmx=False)

    assert response.status == HTTPStatus.SEE_OTHER
    assert response.headers['Location'] == '/demo/tasks'


def testTickFromAnOldPageReloadsThePage(server_port: int) -> None:
    response = _post(server_port, '/demo/tasks/t_demoscpt/tick', {'version': 'old'}, htmx=True)

    assert response.status == HTTPStatus.OK
    assert response.headers['HX-Refresh'] == 'true'
    assert _readTaskStatus(server_port, 't_demoscpt') == 'done'


def testPanelRouteReturnsEditFormOrRejectsUnknownTask(server_port: int) -> None:
    panel = _get(server_port, '/demo/tasks/t_demoscpt/panel?here=%2Fdemo%2Ftasks')
    missing = _get(server_port, '/demo/tasks/t_missing/panel?here=%2Fdemo%2Ftasks')

    assert panel.status == HTTPStatus.OK
    assert 'action="/demo/tasks/t_demoscpt/edit"' in panel.text
    assert '<datalist id="all-tasks">' in panel.text
    assert missing.status == HTTPStatus.BAD_REQUEST


def testClosedFoldIsEmptyUntilOpened(server_port: int) -> None:
    _openGoals(server_port)
    closed = _post(server_port, '/demo/folds', {'key': 't_demoscpt', 'open': '0'}, htmx=True)
    page = _get(server_port, '/demo/tasks')
    body = _get(server_port, '/demo/tasks/fold?key=t_demoscpt&here=%2Fdemo%2Ftasks')

    assert closed.status == HTTPStatus.NO_CONTENT
    assert '<div class="children" id="body-t_demoscpt"></div>' in page.text
    assert body.status == HTTPStatus.OK
    assert 'id="task-t_zeqwej75"' in body.text


def _openGoals(port: int) -> None:
    # the fold of all goals is closed by default, and the page doesn't have the rows of a closed fold
    assert _post(port, '/demo/folds', {'key': 'goals', 'open': '1'}, htmx=True).status == HTTPStatus.NO_CONTENT


def _readPageVersion(port: int) -> str:
    page = _get(port, '/demo/tasks')
    found = re.search(r'id="loom-version" name="version" value="([^"]+)"', page.text)
    assert found is not None
    return found.group(1)


def _readTaskStatus(port: int, task_id: str) -> str:
    panel = _get(port, f'/demo/tasks/{task_id}/panel?here=%2Fdemo%2Ftasks')
    found = re.search(r'<option value="([a-z_]+)" selected>', panel.text)
    assert found is not None
    return found.group(1)


def _get(port: int, path: str) -> _Reply:
    return _request(port, 'GET', path, fields=None, htmx=True)


def _post(port: int, path: str, fields: Mapping[str, str], *, htmx: bool) -> _Reply:
    return _request(port, 'POST', path, fields={'return_to': '/demo/tasks', **fields}, htmx=htmx)


def _request(
    port: int,
    method: str,
    path: str,
    *,
    fields: Mapping[str, str] | None,
    htmx: bool,
) -> _Reply:
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}
    if htmx:
        headers['HX-Request'] = 'true'
    try:
        connection.request(method, path, body=urlencode(fields) if fields is not None else None, headers=headers)
        response = connection.getresponse()
        return _Reply(status=response.status, headers=dict(response.getheaders()), text=response.read().decode())
    finally:
        connection.close()


### vocabulary #########################################################################


@dataclass(frozen=True)
class _Reply:
    status: int
    headers: Mapping[str, str]
    text: str
