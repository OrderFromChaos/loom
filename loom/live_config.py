"""Read loom.toml from disk on each call, and edit loom.toml in place.

tomlkit writes the comments and the formatting of the unchanged parts of the file back as they were.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from datetime import date

import tomlkit
from tomlkit.items import Comment, Item, Key, Table, Whitespace

from loom import config, values
from loom.vocabulary import Area, ConfigError


_DEFAULT_AREA_WINDOWS = ('Mon-Sun 09:00-21:00',)


def saveAreaFinished(area: Area, finished: date | None) -> None:
    """
    Raises:
        ConfigError: the area isn't in loom.toml, or the area is the last open area.
    """
    document = _readConfigDocument()
    tables = document['areas']
    if area not in tables:
        raise ConfigError(f'the area {area!r} is not in loom.toml')

    if finished is None:
        if 'finished' in tables[area]:
            del tables[area]['finished']
    else:
        if not any(name != area and 'finished' not in tables[name] for name in tables):
            raise ConfigError(f'{area!r} is the last open area. Open or add another before finishing it')
        _setKeepingTrivia(tables[area], 'finished', finished)
    _writeConfigDocument(document)


def readAreaOrder() -> dict[Area, int]:
    """Read the switcher position of each area from loom.toml.

    Raises:
        ConfigError: the file doesn't exist or isn't TOML, a table is missing, or an order isn't a positive integer.
    """
    raw = config.readConfigTable(config.CONFIG_PATH)
    order: dict[Area, int] = {}
    try:
        tables = values.enforceTable(raw.get('areas'), '[areas]')
        for area_name, area_value in tables.items():
            area_table = values.enforceTable(area_value, f'[areas.{area_name}]')
            if 'order' in area_table:
                order[Area(area_name)] = values.enforcePositiveInt(area_table['order'], f'[areas.{area_name}] order')
    except ValueError as exc:
        raise ConfigError(f'loom.toml: {exc}') from exc

    return order


def saveAreaOrder(areas: Sequence[Area]) -> None:
    """
    Raises:
        ConfigError: an area isn't in loom.toml, is hidden, or appears twice.
    """
    if len(set(areas)) != len(areas):
        raise ConfigError('an area appears twice in the new order')

    document = _readConfigDocument()
    tables = document['areas']
    for area in areas:
        if area not in tables:
            raise ConfigError(f'the area {area!r} is not in loom.toml')
        if tables[area].get('hidden') is True:
            raise ConfigError(f'{area!r} is hidden. Hidden areas have no place in the switcher')

    for position, area in enumerate(areas, start=1):
        _setKeepingTrivia(tables[area], 'order', position)
    for area_name in tables:
        if tables[area_name].get('hidden') is True and 'order' in tables[area_name]:
            del tables[area_name]['order']
    _writeConfigDocument(document)


def saveNewArea(area_name: str, raw_color: str) -> None:
    """
    Raises:
        ConfigError: the name is malformed, reserved, or taken, or the color isn't "#rrggbb".
    """
    config.checkAreaName(area_name)
    color = config.parseColor(raw_color, f'areas.{area_name}')

    document = _readConfigDocument()
    if area_name in document['areas']:
        raise ConfigError(f'the area {area_name!r} already exists')

    trailing = _popTrailingTrivia(document['areas'][list(document['areas'])[-1]])
    area_table = tomlkit.table()
    area_table['windows'] = list(_DEFAULT_AREA_WINDOWS)
    area_table['color'] = str(color)
    document['areas'][area_name] = area_table
    document['areas'][area_name].value.body.extend(trailing)
    _writeConfigDocument(document)


def readAreaWindowLines(area: Area) -> tuple[str, ...]:
    """
    Raises:
        ConfigError: the file doesn't exist or isn't TOML, a table is missing, or the windows list is malformed.
    """
    raw = config.readConfigTable(config.CONFIG_PATH)
    try:
        areas = values.enforceTable(raw.get('areas'), '[areas]')
        area_table = values.enforceTable(areas.get(area), f'[areas.{area}]')
        return values.enforceStringList(area_table.get('windows'), f'[areas.{area}] windows')
    except ValueError as exc:
        raise ConfigError(f'loom.toml: {exc}') from exc


def saveAreaWindows(area: Area, window_lines: Sequence[str]) -> None:
    """
    Raises:
        ConfigError: the list is empty, or a line doesn't parse.
    """
    if not window_lines:
        raise ConfigError('at least one window is required')
    for line in window_lines:
        config.parseWindow(line, f'areas.{area}')
    document = _readConfigDocument()
    document['areas'][area]['windows'] = list(window_lines)
    _writeConfigDocument(document)


def saveAreaColor(area: Area, raw_color: str) -> None:
    """
    Raises:
        ConfigError: the color isn't "#rrggbb".
    """
    color = config.parseColor(raw_color, f'areas.{area}')
    document = _readConfigDocument()
    document['areas'][area]['color'] = str(color)
    _writeConfigDocument(document)


def savePalette(entries: Sequence[tuple[str, str]]) -> None:
    """
    Raises:
        ConfigError: a name is empty or repeated, a color isn't "#rrggbb", [categories] is malformed, or the category of
            a [categories] rule isn't a name in `entries`.
    """
    seen = set()
    for name, raw_color in entries:
        if not name:
            raise ConfigError('loom.toml [palette]: a name is empty')
        if name in seen:
            raise ConfigError(f'loom.toml [palette]: {name!r} appears twice')
        seen.add(name)
        config.parseColor(raw_color, 'palette')

    for pattern_text, category in readCategoryRuleEntries():
        if category not in seen:
            raise ConfigError(f'{category!r} is still used by the category rule {pattern_text!r}')

    _writeStringTable('palette', entries)


def readCategoryRuleEntries() -> tuple[tuple[str, str], ...]:
    return _readStringTable('categories')


def saveCategoryRules(entries: Sequence[tuple[str, str]]) -> None:
    """
    Raises:
        ConfigError: a pattern is empty, repeated, or doesn't compile, a category isn't a palette name, or [palette] is
            malformed.
    """
    palette_names = {name for name, _ in readPaletteEntries()}
    seen = set()
    for pattern_text, category in entries:
        if not pattern_text:
            raise ConfigError('loom.toml [categories]: a pattern is empty')
        if pattern_text in seen:
            raise ConfigError(f'loom.toml [categories]: {pattern_text!r} appears twice')
        seen.add(pattern_text)
        if category not in palette_names:
            raise ConfigError(f'{category!r} is not a palette category')
        try:
            re.compile(pattern_text, re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f'{pattern_text!r} is not a valid regex: {exc}') from exc

    _writeStringTable('categories', entries)


def readPaletteEntries() -> tuple[tuple[str, str], ...]:
    return _readStringTable('palette')


def _readConfigDocument() -> tomlkit.TOMLDocument:
    return tomlkit.parse(config.CONFIG_PATH.read_text(encoding='utf-8'))


def _setKeepingTrivia(table: Table, key: str, value: object) -> None:
    trailing = _popTrailingTrivia(table)
    table[key] = value
    table.value.body.extend(trailing)


def _popTrailingTrivia(table: Table) -> list[tuple[Key | None, Item]]:
    """Remove the blank lines and comments after the last key of a table.

    tomlkit puts those lines in the body of the table, but the comments are about the next section of the file. A key
    added to the table, or a table appended after the table, would land below the comments.
    """
    trailing: list[tuple[Key | None, Item]] = []
    body = table.value.body
    while body and body[-1][0] is None and isinstance(body[-1][1], (Comment, Whitespace)):
        trailing.insert(0, body.pop())
    return trailing


def _writeConfigDocument(document: tomlkit.TOMLDocument) -> None:
    config_path = config.CONFIG_PATH
    temp_path = config_path.with_name(config_path.name + '.tmp')
    with temp_path.open('w', encoding='utf-8') as handle:
        handle.write(tomlkit.dumps(document))
        handle.flush()
        os.fsync(handle.fileno())
    temp_path.replace(config_path)


def _readStringTable(table_name: str) -> tuple[tuple[str, str], ...]:
    raw = config.readConfigTable(config.CONFIG_PATH)
    try:
        return tuple(values.enforceStringTable(raw.get(table_name, {}), f'[{table_name}]').items())
    except ValueError as exc:
        raise ConfigError(f'loom.toml: {exc}') from exc


def _writeStringTable(table_name: str, entries: Sequence[tuple[str, str]]) -> None:
    document = _readConfigDocument()
    if table_name in document:
        # tomlkit stores the comments of a table in the table object. Edit the table in place to keep the comments
        table = document[table_name]
        for key in list(table):
            if key not in dict(entries):
                del table[key]
        for name, value in entries:
            table[name] = value
    else:
        document[table_name] = dict(entries)
    _writeConfigDocument(document)
