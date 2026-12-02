"""Plan goals and nested tasks into an auto-scheduled calendar.

Run loom from the project root. loom reads loom.local.toml from the current directory:

    $ uv run loom serve              # the web UI. / redirects to the work area
    $ uv run loom serve --area demo  # / redirects to the demo area
    $ uv run loom serve --port 8322  # a second instance beside the always-on one
    $ uv run loom plan               # spawn owed recurring copies in each area without `auto_spawn = false`,
                                     # re-plan each open area, and print each result
    $ uv run loom check              # report integrity problems in the data files of each area

deploy/loom.service is a systemd user service that runs `loom serve` from login.

Modules in reading order:

    vocabulary  the shared types
    values      the type check of one value from loom.local.toml, a data file, or a form field
    config      loom.local.toml -> the frozen CONFIG singleton
    live_config fresh reads and in-place edits of loom.local.toml
    store       reading and writing one area's data files
    graph       hierarchy walks, dependency blocking, integrity problems
    timemap     weekly windows -> free UTC slots
    scheduler   candidate selection and greedy placement
    cadence     the dates of an anchored cadence, and checked cadences
    recurring   templates that stamp out real tasks on a cadence
    triage      staleness and deadline pressure, computed on each call
    coloring    task category or category rules -> calendar color
    web         the local web UI: server, routes, pages, geometry, static files

Exit codes:
    0  success, and check didn't find a problem
    1  check found problems, or a data file can't be read or parsed
    2  the command line or loom.local.toml is unusable
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from enum import Enum

from loom import config, graph, recurring, scheduler, store
from loom.vocabulary import Area, ConfigError, StoreError
from loom.web import server


EXIT_SUCCESS = 0
EXIT_FINDINGS = 1
EXIT_BAD_SETUP = 2

_STANDARD_RECORD_KEYS = frozenset(logging.LogRecord('', 0, '', 0, '', None, None).__dict__) | {'message', 'asctime'}
_LOCATION_KEYS = ('module', 'lineno', 'funcName')

LOG = logging.getLogger('loom')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=[command.value for command in Command])
    # the area names are in loom.local.toml, and loom.local.toml is parsed inside the try below. So argparse doesn't
    # check the name
    parser.add_argument('--area', default='work', help='the area that / redirects to')
    parser.add_argument(
        '--port',
        type=int,
        default=None,
        help='the port to listen on (default: [web] port in loom.local.toml)',
    )
    args = parser.parse_args()
    configureLogging()

    try:
        config.loadConfig(config.CONFIG_PATH)
        match Command(args.command):
            case Command.SERVE:
                return servePages(Area(args.area), args.port)
            case Command.PLAN:
                return printPlans()
            case Command.CHECK:
                return reportProblems()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return EXIT_BAD_SETUP
    except StoreError as exc:
        print(exc, file=sys.stderr)
        return EXIT_FINDINGS


def configureLogging() -> None:
    global LOG
    handler = logging.StreamHandler()
    handler.setFormatter(FieldFormatter())
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)


def servePages(home: Area, port: int | None) -> int:
    if home not in config.CONFIG.areas:
        raise ConfigError(f'--area {home!r} is not in loom.local.toml. Areas: {", ".join(config.CONFIG.areas)}')
    return server.serveForever(home, port if port is not None else config.CONFIG.web.port)


def printPlans() -> int:
    now = datetime.now(UTC)
    for area in config.listOpenAreas():
        spawned = recurring.spawnDueCopies(area, now) if config.CONFIG.areas[area].auto_spawn else 0
        if spawned:
            print(f'{area}: {spawned} recurring task(s) spawned')
        plan = scheduler.runPlan(area, now)
        print(f'{area}: {len(plan.blocks)} blocks planned, {len(plan.unplaced)} unplaced')
        for entry in plan.unplaced:
            print(f'  unplaced {entry.task}: {entry.reason.value}')

    return EXIT_SUCCESS


def reportProblems() -> int:
    total = 0
    for area in config.CONFIG.areas:
        area_store = store.openStore(area)
        problems = graph.listIntegrityProblems(area_store.loadTasks(), area_store.loadGoals())
        for problem in problems:
            print(f'{area}: {problem}')
        total += len(problems)

    print(f'{total} problems found')
    return EXIT_FINDINGS if total else EXIT_SUCCESS


### vocabulary #########################################################################


class Command(Enum):
    SERVE = 'serve'
    PLAN = 'plan'
    CHECK = 'check'


class FieldFormatter(logging.Formatter):
    """The standard formatter of logging discards the extra fields."""

    def format(self, record: logging.LogRecord) -> str:
        extra = {key: value for key, value in record.__dict__.items() if key not in _STANDARD_RECORD_KEYS}
        located = {key: getattr(record, key) for key in _LOCATION_KEYS}
        fields = ' '.join(f'{key}={value}' for key, value in sorted({**located, **extra}.items()))
        return f'{record.levelname} {record.getMessage()} {fields}'


if __name__ == '__main__':
    sys.exit(main())
