"""Handle the GET routes of the pages of an area, the home redirect, and the static files."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Protocol

from loom import config, recurring, scheduler, store, triage
from loom.vocabulary import Area, TaskId
from loom.web import (
    achievements_page,
    calendar_page,
    deadlines_page,
    recurring_page,
    request_fields,
    responses,
    settings_page,
    tasks_page,
)
from loom.web.web_vocabulary import FormError, Request, Response


_STATIC_DIR = Path(__file__).resolve().parent / 'static'
_STATIC_FILES = {
    'style.css': 'text/css; charset=utf-8',
    'calendar.js': 'text/javascript; charset=utf-8',
    'tree.js': 'text/javascript; charset=utf-8',
    'pickers.js': 'text/javascript; charset=utf-8',
    'areas.js': 'text/javascript; charset=utf-8',
    'restore.js': 'text/javascript; charset=utf-8',
    'htmx.min.js': 'text/javascript; charset=utf-8',
}


def handleHome(request: Request) -> Response:
    return responses.buildRedirect(f'/{request.home_area}/calendar')


def handleStatic(request: Request) -> Response:
    file_name = request.match.group('name')
    content_type = _STATIC_FILES.get(file_name)
    if content_type is None:
        return responses.buildErrorPage(HTTPStatus.NOT_FOUND, 'Not found', f'{file_name} is not a static file here')
    body = (_STATIC_DIR / file_name).read_bytes()
    return Response(status=HTTPStatus.OK, body=body, content_type=content_type, location=None)


def handleCalendarPage(request: Request) -> Response:
    """
    Raises:
        FormError: `?week=` isn't a YYYY-MM-DD date.
        StoreError: a data file of this area is unreadable or malformed.
    """
    area = request_fields.readArea(request)
    now = datetime.now(UTC)
    refreshArea(area, now)
    area_store = store.openStore(area)
    events = area_store.loadEvents()

    edit_id = request.query.get('edit')
    body = calendar_page.renderCalendarPage(
        area,
        _computeWeekMonday(request.query.get('week'), now),
        tasks=area_store.loadTasks(),
        plan=area_store.loadPlan(),
        fixed=area_store.loadFixed(),
        events=events,
        now=now,
        edit_event=next((event for event in events if event.id == edit_id), None),
    )
    return responses.buildHtmlResponse(body)


def refreshArea(area: Area, now: datetime) -> None:
    if config.CONFIG.areas[area].auto_spawn and recurring.spawnDueCopies(area, now):
        scheduler.runPlan(area, now)


def _computeWeekMonday(raw_week: str | None, now: datetime) -> date:
    if raw_week:
        try:
            anchor = date.fromisoformat(raw_week)
        except ValueError as exc:
            raise FormError(f'{raw_week!r} is not a YYYY-MM-DD date') from exc
    else:
        anchor = config.computeLocalDate(now)
    return anchor - timedelta(days=anchor.weekday())


def handleTasksPage(request: Request) -> Response:
    """
    Raises:
        StoreError: a data file of this area is unreadable or malformed.
    """
    area = request_fields.readArea(request)
    refreshArea(area, datetime.now(UTC))
    view = tasks_page.readTasksView(area, store.openStore(area))
    return responses.buildHtmlResponse(tasks_page.renderTasksPage(view, tasks_page.readPagePlace(request.query)))


def handleTaskPanel(request: Request) -> Response:
    return _respondWithPart(request, lambda view, place: tasks_page.renderTaskPanel(view, place, _readTaskId(request)))


def handleChildAdder(request: Request) -> Response:
    return _respondWithPart(request, lambda view, place: tasks_page.renderChildAdder(view, place, _readTaskId(request)))


def handleFoldBody(request: Request) -> Response:
    """
    Raises:
        FormError: the key is malformed, or the page doesn't have the fold.
    """
    key = request_fields.readFoldKey(request.query)
    return _respondWithPart(request, lambda view, place: tasks_page.renderFoldBody(view, place, key))


def _respondWithPart(request: Request, render: _PartRenderer) -> Response:
    """
    Raises:
        FormError: `render` returned None.
        StoreError: a data file of this area is unreadable or malformed.
    """
    area = request_fields.readArea(request)
    view = tasks_page.readTasksView(area, store.openStore(area))
    place = tasks_page.readPagePlace(request_fields.readPathQuery(request_fields.readPagePath(request, area)))
    part = render(view, place)
    if part is None:
        raise FormError(f'{request.match.group(0)} names a task or a fold that the tasks page does not have')
    return responses.buildHtmlResponse(part)


def _readTaskId(request: Request) -> TaskId:
    return TaskId(request.match.group('id'))


def handleDeadlinesPage(request: Request) -> Response:
    area = request_fields.readArea(request)
    now = datetime.now(UTC)
    refreshArea(area, now)
    area_store = store.openStore(area)
    tasks = area_store.loadTasks()
    plan = area_store.loadPlan()

    entries = triage.listDeadlineEntries(tasks, area_store.loadGoals(), plan, now)
    return responses.buildHtmlResponse(
        deadlines_page.renderDeadlinesPage(area, entries=entries, plan=plan, tasks=tasks),
    )


def handleAchievementsPage(request: Request) -> Response:
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    body = achievements_page.renderAchievementsPage(area, tasks=area_store.loadTasks(), goals=area_store.loadGoals())
    return responses.buildHtmlResponse(body)


def handleRecurringPage(request: Request) -> Response:
    area = request_fields.readArea(request)
    refreshArea(area, datetime.now(UTC))
    area_store = store.openStore(area)

    body = recurring_page.renderRecurringPage(
        area,
        templates=area_store.loadTemplates(),
        steps=area_store.loadSteps(),
        goals=area_store.loadGoals(),
        tasks=area_store.loadTasks(),
    )
    return responses.buildHtmlResponse(body)


def handleSettingsPage(request: Request) -> Response:
    return responses.buildHtmlResponse(
        settings_page.renderSettingsPage(request_fields.readArea(request), saved='saved' in request.query),
    )


### vocabulary #########################################################################


class _PartRenderer(Protocol):
    def __call__(self, view: tasks_page.TasksView, place: tasks_page.PagePlace) -> str | None: ...
