"""Render the calendar page of one week.

Positions are in wall-clock minutes of each day, so a block on a DST day is drawn at the clock time of the block.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from loom import coloring, config, triage
from loom.vocabulary import (
    MINUTES_PER_DAY,
    MINUTES_PER_HOUR,
    WEEKDAYS,
    Area,
    Color,
    DidEvent,
    FixedEvent,
    LoggedEvent,
    Plan,
    Reason,
    Task,
    TaskId,
    Weekday,
)
from loom.web import block_geometry, page_shell
from loom.web.web_vocabulary import BlockBox, View


_HOUR_REM = 3.2


def renderCalendarPage(
    area: Area,
    week_monday: date,
    *,
    tasks: Mapping[TaskId, Task],
    plan: Plan | None,
    fixed: tuple[FixedEvent, ...],
    events: tuple[LoggedEvent, ...],
    now: datetime,
    edit_event: LoggedEvent | None,
) -> str:
    context = _CalendarContext(
        area=area,
        tasks=tasks,
        here=f'/{area}/calendar?week={week_monday.isoformat()}',
        now=now,
        stale=triage.collectOverdueTaskIds(tasks, now),
    )
    days = [week_monday + timedelta(days=offset) for offset in range(len(WEEKDAYS))]
    planned = (*_buildPlannedItems(context, plan), *_buildFixedItems(context, fixed))
    actual = _buildActualItems(context, events)

    columns = '\n'.join(_renderDay(context, day, planned, actual) for day in days)
    grid_start, grid_end = config.CONFIG.web.computeGridStartMinute(), config.CONFIG.web.computeGridEndMinute()
    day_rem = (grid_end - grid_start) / MINUTES_PER_HOUR * _HOUR_REM
    body = (
        f'{_renderWeekNav(context, week_monday)}'
        f'{_renderUnplacedBanner(context, plan)}'
        f'{_renderStaleBanner(context)}'
        f'<div class="week-scroll"><div class="week" style="--day-rem:{day_rem:.1f}rem" '
        f'data-day-start="{grid_start}" data-day-end="{grid_end}" '
        f'data-scroll-start="{config.CONFIG.web.computeScrollMinute()}">\n'
        f'{_renderGutter()}\n{columns}\n</div></div>'
        f'{_renderLogPanel(context, edit_event)}'
    )
    return page_shell.renderPage(f'{week_monday.isoformat()} calendar', area, View.CALENDAR, body)


def _buildPlannedItems(context: _CalendarContext, plan: Plan | None) -> tuple[_CalendarItem, ...]:
    area = context.area
    items = []
    for block in plan.blocks if plan is not None else ():
        title = page_shell.findTaskTitle(block.task, context.tasks)
        if block.chunk_count > 1:
            title = f'{title} ({block.chunk_number}/{block.chunk_count})'
        css_classes = 'planned'
        if block.task in context.stale and block.end <= context.now:
            css_classes = 'planned stale'
        task = context.tasks.get(block.task)
        tickable = task is not None and task.completed is None

        resize_attributes = ''
        if task is not None and task.completed is None and task.estimate_minutes is not None:
            resize_attributes = (
                f'data-kind="planned" data-endpoint="/{area}/tasks/{block.task}/estimate" '
                f'data-estimate="{task.estimate_minutes}"'
            )

        items.append(
            _CalendarItem(
                title=title,
                start=block.start,
                end=block.end,
                color=coloring.pickTaskColor(task, area) if task is not None else coloring.pickTitleColor(title, area),
                css_classes=css_classes,
                tick_action=f'/{area}/tasks/{block.task}/tick' if tickable else None,
                link=f'/{area}/tasks?focus={block.task}',
                resize_attributes=resize_attributes,
            ),
        )

    return tuple(items)


def _buildFixedItems(context: _CalendarContext, fixed: tuple[FixedEvent, ...]) -> tuple[_CalendarItem, ...]:
    return tuple(
        _CalendarItem(
            title=event.title,
            start=event.start,
            end=event.end,
            color=coloring.pickTitleColor(event.title, context.area),
            css_classes='fixed',
            tick_action=None,
            link=None,
            resize_attributes='',
        )
        for event in fixed
    )


def _buildActualItems(context: _CalendarContext, events: tuple[LoggedEvent, ...]) -> tuple[_CalendarItem, ...]:
    """The resize attributes have the local day, start, end, note, and task of the event, so calendar.js can post the
    whole edit form again after a drag of the bottom edge.
    """
    timezone = config.CONFIG.timezone
    items = []
    for event in events:
        if not isinstance(event, DidEvent):
            continue
        title = event.note
        if event.task is not None and not title:
            title = page_shell.findTaskTitle(event.task, context.tasks)

        local_start = event.start.astimezone(timezone)
        local_end = event.end.astimezone(timezone)
        resize_attributes = (
            f'data-kind="actual" data-endpoint="/{context.area}/log/{event.id}/edit" '
            f'data-day="{local_start.date().isoformat()}" data-start="{local_start.strftime("%H:%M")}" '
            f'data-end="{local_end.strftime("%H:%M")}" data-note="{page_shell.escapeHtml(event.note)}" '
            f'data-task-ref="{event.task or ""}"'
        )
        items.append(
            _CalendarItem(
                title=title,
                start=event.start,
                end=event.end,
                color=coloring.pickTitleColor(title, context.area),
                css_classes='actual',
                tick_action=None,
                link=f'{context.here}&edit={event.id}#log-panel',
                resize_attributes=resize_attributes,
            ),
        )

    return tuple(items)


def _renderDay(
    context: _CalendarContext,
    day: date,
    planned: tuple[_CalendarItem, ...],
    actual: tuple[_CalendarItem, ...],
) -> str:
    HALF_HOUR = MINUTES_PER_HOUR // 2
    grid_start, grid_end = config.CONFIG.web.computeGridStartMinute(), config.CONFIG.web.computeGridEndMinute()
    window = grid_end - grid_start
    lines = '\n'.join(
        f'<div class="hour-line{" half" if mark % MINUTES_PER_HOUR else ""}" '
        f'style="top:{(mark - grid_start) * 100.0 / window}%"></div>'
        for mark in _listMinuteMarks(HALF_HOUR)
    )

    day_planned = [item for item in planned if _visibleOnDay(day, item)]
    day_actual = [item for item in actual if _visibleOnDay(day, item)]
    lanes = [(_PLANNED_LANE, day_planned), (_ACTUAL_LANE, day_actual)]
    if not day_actual:
        lanes = [(_FULL_LANE, day_planned)]
    elif not day_planned:
        lanes = [(_FULL_LANE, day_actual)]

    rendered_blocks = []
    for lane, on_day in lanes:
        spans = [(_computeMinuteOfDay(day, item.start), _computeMinuteOfDay(day, item.end)) for item in on_day]
        for item, box in zip(on_day, block_geometry.computeBlockBoxes(spans, grid_start, grid_end), strict=True):
            if box is not None:
                rendered_blocks.append(_renderCalendarItem(context, item, box, lane))

    head_class = 'day-head today' if day == config.computeLocalDate(context.now) else 'day-head'
    blocks = '\n'.join(rendered_blocks)
    return (
        f'<div class="day" data-date="{day.isoformat()}">'
        f'<div class="{head_class}">{Weekday.findForDate(day).value} {day.day}</div>'
        f'<div class="day-body">{lines}\n{blocks}</div></div>'
    )


def _renderCalendarItem(
    context: _CalendarContext,
    item: _CalendarItem,
    box: BlockBox,
    lane: _Lane,
) -> str:
    width = (lane.right_percent - lane.left_percent) / box.column_count
    left = lane.left_percent + box.column_index * width

    start_text = item.start.astimezone(config.CONFIG.timezone).strftime('%H:%M')
    end_text = item.end.astimezone(config.CONFIG.timezone).strftime('%H:%M')

    tick = ''
    if item.tick_action is not None:
        tick = page_shell.renderPostButton(
            item.tick_action,
            '✓',
            button_class='tick',
            form_class='tick-form',
            return_to=context.here,
            title='mark done',
        )
    title = page_shell.escapeHtml(item.title)
    if item.link is not None:
        title = f'<a href="{item.link}">{title}</a>'
    handle = '<div class="resize-handle" title="drag to change the duration"></div>' if item.resize_attributes else ''

    style = (
        f'top:{box.top_percent:.3f}%;height:{box.height_percent:.3f}%;'
        f'left:{left:.2f}%;width:{width:.2f}%;--block-color:{item.color}'
    )
    tooltip = page_shell.escapeHtml(f'{start_text}-{end_text}  {item.title}')
    return (
        f'<div class="block {item.css_classes}" style="{style}" title="{tooltip}" {item.resize_attributes}>'
        f'<span class="block-title">{title}</span> '
        f'<span class="block-time">{start_text}&ndash;{end_text}</span>{tick}{handle}</div>'
    )


def _renderWeekNav(context: _CalendarContext, week_monday: date) -> str:
    previous_week = (week_monday - timedelta(weeks=1)).isoformat()
    next_week = (week_monday + timedelta(weeks=1)).isoformat()
    base = f'/{context.area}/calendar'
    reschedule = page_shell.renderPostButton(
        f'/{context.area}/reschedule',
        'Reschedule',
        button_class='button',
        form_class='inline-form reschedule',
        return_to=context.here,
        title='re-plan after editing files by hand',
    )
    return (
        f'<div class="week-nav">'
        f'<a class="button" href="{base}?week={previous_week}">&larr;</a>'
        f'<a class="button" href="{base}">today</a>'
        f'<a class="button" href="{base}?week={next_week}">&rarr;</a>'
        f'<span class="week-title">week of {week_monday.isoformat()}</span>'
        f'{reschedule}'
        f'</div>'
    )


def _renderUnplacedBanner(context: _CalendarContext, plan: Plan | None) -> str:
    if plan is None or not plan.unplaced:
        return ''

    entries = '\n'.join(
        f'<li><a href="/{context.area}/tasks?focus={entry.task}">'
        f'{page_shell.escapeHtml(page_shell.findTaskTitle(entry.task, context.tasks))}</a>'
        f' &mdash; {_describeReason(entry.reason)}</li>'
        for entry in plan.unplaced
    )
    return f'<div class="banner warn"><strong>{len(plan.unplaced)} not scheduled:</strong><ul>{entries}</ul></div>'


def _describeReason(reason: Reason) -> str:
    match reason:
        case Reason.NO_ESTIMATE:
            return 'no duration estimate'
        case Reason.DEPENDENCY_BLOCKED:
            return 'waiting on an unfinished dependency'
        case Reason.NO_ROOM:
            return 'no free time left in the horizon'
        case Reason.MISSES_DEADLINE:
            return 'cannot finish before its deadline'


def _renderStaleBanner(context: _CalendarContext) -> str:
    if not context.stale:
        return ''

    tasks = context.tasks
    entries = '\n'.join(
        f'<li><a href="/{context.area}/tasks?focus={task_id}">'
        f'{page_shell.escapeHtml(page_shell.findTaskTitle(task_id, tasks))}</a></li>'
        for task_id in sorted(context.stale, key=lambda task_id: (tasks[task_id].deadline, task_id))
    )
    heading = f'<strong>{len(context.stale)} stale (past deadline):</strong>'
    return f'<div class="banner stale-banner">{heading}<ul>{entries}</ul></div>'


def _renderGutter() -> str:
    grid_start, grid_end = config.CONFIG.web.computeGridStartMinute(), config.CONFIG.web.computeGridEndMinute()
    window = grid_end - grid_start
    labels = '\n'.join(
        f'<div class="hour-label" style="top:{(mark - grid_start) * 100.0 / window}%">'
        f'{mark % MINUTES_PER_DAY // MINUTES_PER_HOUR:02d}</div>'
        for mark in _listMinuteMarks(MINUTES_PER_HOUR)
    )
    return f'<div class="gutter"><div class="day-head"></div><div class="day-body">{labels}</div></div>'


def _renderLogPanel(context: _CalendarContext, edit_event: LoggedEvent | None) -> str:
    area = context.area
    timezone = config.CONFIG.timezone
    if isinstance(edit_event, DidEvent):
        action = f'/{area}/log/{edit_event.id}/edit'
        heading = 'Edit logged event'
        day_value = edit_event.start.astimezone(timezone).date().isoformat()
        start_value = edit_event.start.astimezone(timezone).strftime('%H:%M')
        end_value = edit_event.end.astimezone(timezone).strftime('%H:%M')
        note_value = edit_event.note
        task_value = edit_event.task
        delete = page_shell.renderPostButton(
            f'/{area}/log/{edit_event.id}/delete',
            'delete',
            button_class='button danger',
            return_to=context.here,
        )
    else:
        action = f'/{area}/log'
        heading = 'Log what actually happened'
        day_value = ''
        start_value = ''
        end_value = ''
        note_value = ''
        task_value = None
        delete = ''

    by_title = sorted(context.tasks.values(), key=lambda task: task.title.lower())
    options = page_shell.renderOptions((('', '(no task)'), *((task.id, task.title) for task in by_title)), task_value)
    note_attribute = page_shell.escapeHtml(note_value)
    return (
        f'<div class="log-panel" id="log-panel"><h2>{heading}</h2>'
        f'<form method="post" action="{action}" class="log-form" id="log-form">'
        f'<input type="hidden" name="return_to" value="{page_shell.escapeHtml(context.here)}">'
        f'<label>date <input type="date" name="day" required value="{day_value}"></label>'
        f'<label>from <input type="time" name="start" required value="{start_value}"></label>'
        f'<label>to <input type="time" name="end" required value="{end_value}"></label>'
        f'<label>what <input type="text" name="note" required id="log-note" value="{note_attribute}"></label>'
        f'<label>task <select name="task">{options}</select></label>'
        f'<button class="button">save</button></form>{delete}</div>'
    )


def _visibleOnDay(day: date, item: _CalendarItem) -> bool:
    return (
        _computeMinuteOfDay(day, item.end) > config.CONFIG.web.computeGridStartMinute()
        and _computeMinuteOfDay(day, item.start) < config.CONFIG.web.computeGridEndMinute()
    )


def _computeMinuteOfDay(day: date, moment: datetime) -> int:
    """When the grid ends after 24:00, a moment after midnight lands in the column of the previous day."""
    local = moment.astimezone(config.CONFIG.timezone)
    return (local.date() - day).days * MINUTES_PER_DAY + local.hour * MINUTES_PER_HOUR + local.minute


def _listMinuteMarks(step: int) -> tuple[int, ...]:
    first = -(-config.CONFIG.web.computeGridStartMinute() // step) * step
    return tuple(range(first, config.CONFIG.web.computeGridEndMinute() + 1, step))


### vocabulary #########################################################################


@dataclass(frozen=True)
class _Lane:
    left_percent: float
    right_percent: float


_PLANNED_LANE = _Lane(left_percent=2.0, right_percent=62.0)
# the lanes overlap in the middle, so a plan block and a logged event of the same time can be compared
_ACTUAL_LANE = _Lane(left_percent=50.0, right_percent=98.0)
_FULL_LANE = _Lane(left_percent=2.0, right_percent=98.0)


@dataclass(frozen=True)
class _CalendarContext:
    area: Area
    tasks: Mapping[TaskId, Task]
    here: str
    now: datetime
    stale: frozenset[TaskId]


@dataclass(frozen=True)
class _CalendarItem:
    title: str
    start: datetime
    end: datetime
    color: Color
    css_classes: str
    tick_action: str | None
    link: str | None
    resize_attributes: str
