"""Parse loom.local.toml into the frozen CONFIG singleton.

An area window is one day or an inclusive range of days, then a time range:

    Mon-Fri 09:00-12:00
    Sat 10:00-18:00
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from loom import values
from loom.vocabulary import (
    WEEKDAYS,
    Area,
    AreaConfig,
    Category,
    CategoryRule,
    Color,
    Config,
    ConfigError,
    SchedulerConfig,
    WebConfig,
    Weekday,
    WeeklyWindow,
)


CONFIG_PATH = Path('loom.local.toml')

CONFIG: Config


def loadConfig(config_path: Path) -> None:
    """
    Raises:
        ConfigError: the file doesn't exist or isn't TOML, or an entry is malformed.
    """
    global CONFIG
    CONFIG = parseConfig(config_path)


def parseConfig(config_path: Path) -> Config:
    """
    Raises:
        ConfigError: the file doesn't exist or isn't TOML, or an entry is malformed.
    """
    raw = readConfigTable(config_path)
    try:
        palette = _parsePalette(raw.get('palette', {}))
        return Config(
            timezone=_parseTimezone(values.enforceString(raw.get('timezone'), 'timezone')),
            data_root=Path(values.enforceString(raw.get('data_root'), 'data_root')),
            horizon_days=values.enforcePositiveInt(raw.get('horizon_days'), 'horizon_days'),
            scheduler=_parseScheduler(values.enforceTable(raw.get('scheduler'), '[scheduler]')),
            web=_parseWeb(values.enforceTable(raw.get('web'), '[web]')),
            areas=_parseAreas(values.enforceTable(raw.get('areas'), '[areas]')),
            palette=palette,
            categories=_parseCategories(raw.get('categories', {}), palette),
        )
    except ValueError as exc:
        raise ConfigError(f'{config_path}: {exc}') from exc


def readConfigTable(config_path: Path) -> dict[str, object]:
    if not config_path.is_file():
        LEGACY_CONFIG_NAME = 'loom.toml'
        legacy_path = config_path.with_name(LEGACY_CONFIG_NAME)
        if legacy_path.is_file():
            raise ConfigError(
                f'{config_path} not found. Rename {legacy_path} to {config_path}. Old commits of loom track '
                f'{LEGACY_CONFIG_NAME}, so git can overwrite or delete {legacy_path} on a checkout of an old commit',
            )
        raise ConfigError(f'{config_path} not found (run from the project root)')
    try:
        with config_path.open('rb') as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f'{config_path}: {exc}') from exc


def _parsePalette(table: object) -> dict[Category, Color]:
    return {
        Category(key): parseColor(value, 'palette') for key, value in values.enforceTable(table, '[palette]').items()
    }


def parseColor(raw_color: object, section: str) -> Color:
    HEX_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')
    if not isinstance(raw_color, str) or not HEX_COLOR.match(raw_color):
        raise ValueError(f'[{section}] color must be "#rrggbb", got {raw_color!r}')
    return Color(raw_color)


def _parseTimezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f'unknown timezone {timezone_name!r}') from exc


def _parseScheduler(table: Mapping[str, object]) -> SchedulerConfig:
    parsed = SchedulerConfig(
        min_chunk_minutes=values.enforcePositiveInt(table.get('min_chunk_minutes'), '[scheduler] min_chunk_minutes'),
        max_chunk_minutes=values.enforcePositiveInt(table.get('max_chunk_minutes'), '[scheduler] max_chunk_minutes'),
        stale_grace_minutes=values.enforcePositiveInt(
            table.get('stale_grace_minutes'),
            '[scheduler] stale_grace_minutes',
        ),
    )
    if parsed.min_chunk_minutes > parsed.max_chunk_minutes:
        raise ValueError('[scheduler] min_chunk_minutes exceeds max_chunk_minutes')

    return parsed


def _parseWeb(table: Mapping[str, object]) -> WebConfig:
    parsed = WebConfig(
        port=values.enforcePositiveInt(table.get('port'), '[web] port'),
        day_start=_parseClock(values.enforceString(table.get('day_start'), '[web] day_start'), 'web'),
        day_end=_parseClock(values.enforceString(table.get('day_end'), '[web] day_end'), 'web'),
        scroll_start=_parseClock(values.enforceString(table.get('scroll_start'), '[web] scroll_start'), 'web'),
    )
    if not parsed.computeGridStartMinute() <= parsed.computeScrollMinute() < parsed.computeGridEndMinute():
        raise ValueError('[web] scroll_start must fall inside the day span')

    return parsed


def _parseClock(clock_text: str, section: str) -> time:
    try:
        return time.fromisoformat(clock_text)
    except ValueError as exc:
        raise ValueError(f'[{section}] {clock_text!r} is not a HH:MM time') from exc


def _parseAreas(table: Mapping[str, object]) -> dict[Area, AreaConfig]:
    if not table:
        raise ValueError('[areas] at least one [areas.<name>] table is required')

    areas: dict[Area, AreaConfig] = {}
    for area_name in table:
        checkAreaName(area_name)
        section = f'areas.{area_name}'
        area_table = values.enforceTable(table[area_name], f'[{section}]')
        window_lines = values.enforceStringList(area_table.get('windows'), f'[{section}] windows')
        if not window_lines:
            raise ValueError(f'[{section}] "windows" must be a non-empty list')

        windows = [parseWindow(line, section) for line in window_lines]

        finished = area_table.get('finished')
        # datetime is a subclass of date. Reject a datetime too
        if finished is not None and (not isinstance(finished, date) or isinstance(finished, datetime)):
            raise ValueError(f'[{section}] "finished" must be a bare date, like 2026-10-16')

        hidden = values.enforceBool(area_table.get('hidden', False), f'[{section}] hidden')
        if 'order' in area_table:
            # the order can change while the server runs, so CONFIG doesn't have the order. Check the value here
            values.enforcePositiveInt(area_table['order'], f'[{section}] order')

        areas[Area(area_name)] = AreaConfig(
            windows=tuple(windows),
            color=parseColor(area_table.get('color'), section),
            finished=finished,
            hidden=hidden,
            auto_spawn=values.enforceBool(area_table.get('auto_spawn', True), f'[{section}] auto_spawn'),
        )

    if all(settings.finished is not None for settings in areas.values()):
        raise ValueError('[areas] every area is finished. At least one must stay open')

    return areas


def checkAreaName(area_name: str) -> None:
    # an area name is a URL path segment and a directory name under data_root
    AREA_NAME = re.compile(r'^[a-z][a-z0-9-]*$')
    RESERVED_AREA_NAMES = frozenset({'static'})
    if not AREA_NAME.match(area_name):
        raise ValueError(f'area name {area_name!r} must be a lowercase slug, like "zed" or "side-project"')
    if area_name in RESERVED_AREA_NAMES:
        raise ValueError(f'area name {area_name!r} is reserved')


def parseWindow(window_text: str, section: str) -> WeeklyWindow:
    parts = window_text.split(' ')
    if len(parts) != 2 or parts[1].count('-') != 1:
        raise ValueError(f'[{section}] window {window_text!r} is not "Days HH:MM-HH:MM"')

    start_text, end_text = parts[1].split('-')
    window = WeeklyWindow(
        days=_parseDays(parts[0], section),
        start=_parseClock(start_text, section),
        end=_parseClock(end_text, section),
    )
    if window.start >= window.end:
        raise ValueError(f'[{section}] window {window_text!r} ends before it starts')

    return window


def _parseDays(days_text: str, section: str) -> frozenset[Weekday]:
    try:
        ends = [Weekday(name) for name in days_text.split('-')]
    except ValueError as exc:
        raise ValueError(
            f'[{section}] unknown day in {days_text!r} (use {", ".join(day.value for day in WEEKDAYS)})',
        ) from exc
    if len(ends) == 1:
        return frozenset(ends)
    if len(ends) != 2 or WEEKDAYS.index(ends[0]) > WEEKDAYS.index(ends[1]):
        raise ValueError(f'[{section}] day range {days_text!r} must run forward, like "Mon-Fri"')
    return frozenset(WEEKDAYS[WEEKDAYS.index(ends[0]) : WEEKDAYS.index(ends[1]) + 1])


def _parseCategories(table: object, palette: Mapping[Category, Color]) -> tuple[CategoryRule, ...]:
    rules = []
    for pattern_text, category in values.enforceStringTable(table, '[categories]').items():
        if category not in palette:
            raise ValueError(
                f'[categories] {pattern_text!r} points at {category!r}, which is not a palette category',
            )
        try:
            pattern = re.compile(pattern_text, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f'[categories] {pattern_text!r} is not a valid regex: {exc}') from exc
        rules.append(CategoryRule(pattern=pattern, category=Category(category)))

    return tuple(rules)


def listOpenAreas() -> tuple[Area, ...]:
    return tuple(area for area, settings in CONFIG.areas.items() if settings.finished is None)


def computeLocalDate(moment: datetime) -> date:
    return moment.astimezone(CONFIG.timezone).date()
