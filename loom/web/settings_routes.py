"""Handle the POST routes that edit loom.local.toml.

Each route but the switcher order restarts the server, because `loadConfig()` reads loom.local.toml at startup.
"""

from __future__ import annotations

from datetime import UTC, datetime

from loom import config, live_config
from loom.vocabulary import Area
from loom.web import request_fields, responses
from loom.web.web_vocabulary import FormError, Request, Response


def handleSaveWindows(request: Request) -> Response:
    """
    Raises:
        FormError: the windows field is empty.
        InvalidSettingError: a window line doesn't parse.
    """
    area = request_fields.readArea(request)
    lines = [line.strip() for line in request_fields.readFormText(request.form, 'windows').splitlines() if line.strip()]
    live_config.saveAreaWindows(area, lines)
    return responses.buildRestartPage(request_fields.readReturnTarget(request, area))


def handleSaveAreaColor(request: Request) -> Response:
    """
    Raises:
        FormError: the color field is empty.
        InvalidSettingError: the color isn't "#rrggbb".
    """
    area = request_fields.readArea(request)
    live_config.saveAreaColor(area, request_fields.readFormText(request.form, 'color'))
    return responses.buildRestartPage(request_fields.readReturnTarget(request, area))


def handleSavePalette(request: Request) -> Response:
    """
    Raises:
        FormError: a line isn't "Name #rrggbb".
        InvalidSettingError: a name is empty or repeats, a color isn't "#rrggbb", or a category rule uses a removed
            preset.
        ConfigError: [categories] in loom.local.toml is malformed.
    """
    entries = _parseLinePairs(request.form.get('palette', ''), separator=' ', shape='Name #rrggbb')
    live_config.savePalette(entries)
    return responses.buildRestartPage(request_fields.readReturnTarget(request, request_fields.readArea(request)))


def _parseLinePairs(raw_lines: str, *, separator: str, shape: str) -> list[tuple[str, str]]:
    entries = []
    for line in raw_lines.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        left, found, right = stripped.rpartition(separator)
        if not (found and left.strip() and right.strip()):
            raise FormError(f'{stripped!r} is not "{shape}"')
        entries.append((left.strip(), right.strip()))

    return entries


def handleSaveCategories(request: Request) -> Response:
    """
    Raises:
        FormError: a line isn't "pattern -> Category".
        InvalidSettingError: a pattern is empty, repeats, or doesn't compile, or a category isn't a palette name.
        ConfigError: [palette] in loom.local.toml is malformed.
    """
    entries = _parseLinePairs(request.form.get('categories', ''), separator=' -> ', shape='pattern -> Category')
    live_config.saveCategoryRules(entries)
    return responses.buildRestartPage(request_fields.readReturnTarget(request, request_fields.readArea(request)))


def handleAddArea(request: Request) -> Response:
    """
    Raises:
        FormError: the name or the color field is empty.
        InvalidSettingError: the name is malformed, reserved, or taken, or the color isn't "#rrggbb".
    """
    area_name = request_fields.readFormText(request.form, 'name').strip().lower()
    live_config.saveNewArea(area_name, request_fields.readFormText(request.form, 'color').strip())
    return responses.buildRestartPage(f'/{area_name}/settings?saved=1')


def handleSaveAreaOrder(request: Request) -> Response:
    """
    Raises:
        FormError: the order field is empty.
        InvalidSettingError: a name isn't an area in loom.local.toml, is hidden, or repeats.
    """
    areas = [
        Area(area_name) for area_name in request_fields.readFormText(request.form, 'order').split(',') if area_name
    ]
    live_config.saveAreaOrder(areas)
    return responses.buildReturnRedirect(request, request_fields.readArea(request))


def handleFinishArea(request: Request) -> Response:
    """
    Raises:
        InvalidSettingError: the area isn't in loom.local.toml, or the area is the last open area.
    """
    area = request_fields.readArea(request)
    live_config.saveAreaFinished(area, config.computeLocalDate(datetime.now(UTC)))

    still_open = sorted(
        (other for other in config.listOpenAreas() if other != area),
        key=lambda other: config.CONFIG.areas[other].hidden,
    )
    landing = request.home_area if request.home_area in still_open else still_open[0]
    return responses.buildRestartPage(f'/{landing}/tasks')


def handleReopenArea(request: Request) -> Response:
    """
    Raises:
        InvalidSettingError: the area isn't in loom.local.toml.
    """
    area = request_fields.readArea(request)
    live_config.saveAreaFinished(area, None)
    return responses.buildRestartPage(f'/{area}/tasks')
