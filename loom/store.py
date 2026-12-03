"""Read and write the files in one area's data directory.

One tasks.json record:

    "t_demoscpt": {"title": "Write demo script", "status": "todo", "parent": null,
                   "goal": "g_shipdemo", "blocked_by": [],
                   "notes": "Walk through ingest -> dashboard -> alerting.",
                   "estimate_minutes": 120, "deadline": "2026-09-25", "auto_schedule": true,
                   "priority": "high", "created": "2026-09-13T17:05:00+00:00", "completed": null,
                   "origin": null, "color": null, "not_before": null}

One events.jsonl line of each shape:

    {"id": "e_it6sfkyt", "kind": "did", "at": "2026-09-14T01:24:18.905357+00:00",
     "start": "2026-09-13T17:00:00+00:00", "end": "2026-09-13T18:30:00+00:00",
     "note": "Reviewed passport requirements instead of working", "task": null, "source": "manual"}
    {"id": "e_v4ve35mw", "kind": "ack", "at": "2026-09-14T01:24:31.684113+00:00", "task": "t_prreview"}

A save raises StoreConflictError when the file changed on disk after the Store last read or wrote the file. So an edit
made by hand or by an LLM while the server runs isn't overwritten.

An append to a .jsonl file isn't atomic, and doesn't check for a conflict.

The records of goals.json, tasks.json, recurring.json, and recurring_steps.json are parsed once for each mtime of the
file, and later loads of the same mtime return the parsed records.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TypeVar, cast

from loom import cadence, config, values
from loom.vocabulary import (
    WEEKDAYS,
    AckEvent,
    Area,
    Cadence,
    CadenceError,
    Category,
    DidEvent,
    EventId,
    EventKind,
    EventSource,
    FixedEvent,
    FoldKey,
    Goal,
    GoalId,
    IntervalCadence,
    LoggedEvent,
    MonthlyCadence,
    Plan,
    PlanBlock,
    Preferences,
    Priority,
    Reason,
    RecurringId,
    RecurringStep,
    RecurringTask,
    Status,
    StepId,
    StoreConflictError,
    StoreError,
    Task,
    TaskId,
    TaskOrder,
    Unplaced,
    Weekday,
    WeekdayCadence,
    YearlyCadence,
)


_GOALS_FILE = 'goals.json'
_TASKS_FILE = 'tasks.json'
_RECURRING_FILE = 'recurring.json'
_STEPS_FILE = 'recurring_steps.json'
_FIXED_FILE = 'fixed.json'
_PLAN_FILE = 'plan.json'
_HISTORY_FILE = 'plan_history.jsonl'
_EVENTS_FILE = 'events.jsonl'
_PREFERENCES_FILE = 'preferences.json'
_FOLDS_FILE = 'folds.json'
_FORMAT_VERSION = 1

LOG = logging.getLogger('loom')

_DEFAULT_PREFERENCES = Preferences(order=TaskOrder.DEADLINE)
_RECORD_CACHE: dict[Path, _ParsedRecords] = {}


def openStore(area: Area) -> Store:
    return Store(config.CONFIG.data_root / area)


def generateTaskId() -> TaskId:
    return TaskId('t_' + _generateSlug())


def generateGoalId() -> GoalId:
    return GoalId('g_' + _generateSlug())


def generateEventId() -> EventId:
    return EventId('e_' + _generateSlug())


def generateRecurringId() -> RecurringId:
    return RecurringId('r_' + _generateSlug())


def generateStepId() -> StepId:
    return StepId('s_' + _generateSlug())


def _generateSlug() -> str:
    ID_ALPHABET = 'abcdefghijklmnopqrstuvwxyz234567'
    ID_LENGTH = 8
    return ''.join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))


class Store:
    """Load a file before a save of the file."""

    def __init__(self, area_directory: Path) -> None:
        self.area_directory = area_directory
        self._mtimes: dict[str, int | None] = {}
        area_directory.mkdir(parents=True, exist_ok=True)

    def loadGoals(self) -> dict[GoalId, Goal]:
        return {goal.id: goal for goal in self._loadRecords(_GOALS_FILE, 'goals', _parseGoal)}

    def saveGoals(self, goals: Mapping[GoalId, Goal]) -> None:
        self._saveJson(_GOALS_FILE, {'goals': {goal_id: _serializeGoal(goal) for goal_id, goal in goals.items()}})

    def loadTasks(self) -> dict[TaskId, Task]:
        return {task.id: task for task in self._loadRecords(_TASKS_FILE, 'tasks', _parseTask)}

    def saveTasks(self, tasks: Mapping[TaskId, Task]) -> None:
        self._saveJson(_TASKS_FILE, {'tasks': {task_id: _serializeTask(task) for task_id, task in tasks.items()}})

    def loadTemplates(self) -> dict[RecurringId, RecurringTask]:
        return {template.id: template for template in self._loadRecords(_RECURRING_FILE, 'recurring', _parseTemplate)}

    def saveTemplates(self, templates: Mapping[RecurringId, RecurringTask]) -> None:
        records = {template_id: _serializeTemplate(template) for template_id, template in templates.items()}
        self._saveJson(_RECURRING_FILE, {'recurring': records})

    def loadSteps(self) -> dict[StepId, RecurringStep]:
        return {step.id: step for step in self._loadRecords(_STEPS_FILE, 'steps', _parseStep)}

    def saveSteps(self, steps: Mapping[StepId, RecurringStep]) -> None:
        self._saveJson(_STEPS_FILE, {'steps': {step_id: _serializeStep(step) for step_id, step in steps.items()}})

    def loadFixed(self) -> tuple[FixedEvent, ...]:
        """Return an empty tuple when fixed.json doesn't exist.

        Raises:
            StoreError: the file can't be read or parsed, or an event is malformed.
        """
        raw = self._loadJson(_FIXED_FILE)
        if raw is None:
            return ()
        data_path = self.area_directory / _FIXED_FILE
        records = raw.get('events')
        if not isinstance(records, list):
            raise _reject(data_path, '"events" must be a list')
        return tuple(_parseFixed(raw_record, data_path) for raw_record in records)

    def loadPlan(self) -> Plan | None:
        """Return None when plan.json doesn't exist.

        Raises:
            StoreError: plan.json can't be read or parsed, or a block, an unplaced entry, or the at_risk list is
                malformed.
        """
        raw = self._loadJson(_PLAN_FILE)
        if raw is None:
            return None

        data_path = self.area_directory / _PLAN_FILE
        raw_blocks = raw.get('blocks')
        raw_unplaced = raw.get('unplaced')
        if not isinstance(raw_blocks, list) or not isinstance(raw_unplaced, list):
            raise _reject(data_path, '"blocks" and "unplaced" must be lists')

        try:
            return Plan(
                generated=_parseTimestamp(raw.get('generated'), 'generated'),
                blocks=tuple(_parseBlock(raw_record) for raw_record in raw_blocks),
                unplaced=tuple(_parseUnplaced(raw_record) for raw_record in raw_unplaced),
                at_risk=tuple(
                    TaskId(task_id) for task_id in values.enforceStringList(raw.get('at_risk', []), 'at_risk')
                ),
            )
        except ValueError as exc:
            raise _reject(data_path, str(exc)) from exc

    def savePlan(self, plan: Plan) -> None:
        payload: dict[str, object] = {
            'generated': plan.generated.isoformat(),
            'blocks': [_serializeBlock(block) for block in plan.blocks],
            'unplaced': [{'task': entry.task, 'reason': entry.reason.value} for entry in plan.unplaced],
            'at_risk': list(plan.at_risk),
        }
        self._saveJson(_PLAN_FILE, payload)

    def loadPreferences(self) -> Preferences:
        """Return _DEFAULT_PREFERENCES when preferences.json doesn't exist.

        Raises:
            StoreError: the file can't be read or parsed, or the order is malformed.
        """
        raw = self._loadJson(_PREFERENCES_FILE)
        if raw is None:
            return _DEFAULT_PREFERENCES
        try:
            return Preferences(order=TaskOrder(values.enforceString(raw.get('order'), 'order')))
        except ValueError as exc:
            raise _reject(self.area_directory / _PREFERENCES_FILE, str(exc)) from exc

    def savePreferences(self, preferences: Preferences) -> None:
        self._saveJson(_PREFERENCES_FILE, {'order': preferences.order.value})

    def loadFolds(self) -> dict[FoldKey, bool]:
        """Return the open state of each fold that the user opened or closed on the tasks page. Return an empty dict
        when folds.json doesn't exist.

        Raises:
            StoreError: the file can't be read or parsed, or a state isn't a bool.
        """
        raw = self._loadJson(_FOLDS_FILE)
        if raw is None:
            return {}
        records = raw.get('folds')
        if not isinstance(records, dict) or not all(isinstance(state, bool) for state in records.values()):
            raise _reject(self.area_directory / _FOLDS_FILE, '"folds" must be an object of true or false values')
        return {FoldKey(key): state for key, state in records.items()}

    def saveFolds(self, folds: Mapping[FoldKey, bool]) -> None:
        self._saveJson(_FOLDS_FILE, {'folds': dict(folds)})

    def computeVersion(self) -> str:
        """Return a value that changes on each write to a file of the tasks page, other than folds.json."""
        VERSIONED_FILES = (_TASKS_FILE, _GOALS_FILE, _PLAN_FILE, _PREFERENCES_FILE)
        stamps = []
        for file_name in VERSIONED_FILES:
            data_path = self.area_directory / file_name
            stamps.append(str(data_path.stat().st_mtime_ns) if data_path.is_file() else '-')
        return '.'.join(stamps)

    def loadPlanHistory(self) -> tuple[PlanBlock, ...]:
        return self._loadJsonl(_HISTORY_FILE, _parseBlock)

    def retireBlocks(self, blocks: Iterable[PlanBlock], retired_at: datetime) -> None:
        rows = []
        for block in blocks:
            row = _serializeBlock(block)
            row['retired'] = retired_at.isoformat()
            rows.append(row)
        if rows:
            self._append(_HISTORY_FILE, rows)

    def loadEvents(self) -> tuple[LoggedEvent, ...]:
        return self._loadJsonl(_EVENTS_FILE, _parseEvent)

    def appendEvent(self, event: LoggedEvent) -> None:
        self._append(_EVENTS_FILE, [_serializeEvent(event)])

    def rewriteEvents(self, events: Iterable[LoggedEvent]) -> None:
        lines = [json.dumps(_serializeEvent(event), ensure_ascii=False) for event in events]
        self._save(_EVENTS_FILE, ''.join(line + '\n' for line in lines))

    def _loadRecords(
        self,
        file_name: str,
        key: str,
        parse_record: Callable[[str, object, Path], _T],
    ) -> tuple[_T, ...]:
        global _RECORD_CACHE
        data_path = self.area_directory / file_name
        cached = _RECORD_CACHE.get(data_path)
        if cached is not None and data_path.is_file() and data_path.stat().st_mtime_ns == cached.mtime_ns:
            self._mtimes[file_name] = cached.mtime_ns
            # the cache has the records of one file, and each file has one record type
            return cast(tuple[_T, ...], cached.records)

        raw = self._loadJson(file_name)
        if raw is None:
            return ()
        records = raw.get(key)
        if not isinstance(records, dict):
            raise _reject(data_path, f'"{key}" must be an object of id-keyed records')
        parsed = tuple(parse_record(raw_id, raw_record, data_path) for raw_id, raw_record in records.items())
        mtime_ns = self._mtimes[file_name]
        if mtime_ns is not None:
            _RECORD_CACHE[data_path] = _ParsedRecords(mtime_ns=mtime_ns, records=parsed)
        return parsed

    def _loadJson(self, file_name: str) -> dict[str, object] | None:
        data_path = self.area_directory / file_name
        if not data_path.is_file():
            self._mtimes[file_name] = None
            return None

        self._mtimes[file_name] = data_path.stat().st_mtime_ns
        try:
            file_text = data_path.read_text(encoding='utf-8')
        except OSError as exc:
            raise _reject(data_path, f'unreadable: {exc}') from exc

        try:
            parsed = json.loads(file_text)
        except json.JSONDecodeError as exc:
            raise _reject(data_path, f'not valid JSON: {exc}') from exc

        if not isinstance(parsed, dict):
            raise _reject(data_path, 'top level must be a JSON object')
        if parsed.get('format') != _FORMAT_VERSION:
            raise _reject(data_path, f'unsupported format {parsed.get("format")!r} (expected {_FORMAT_VERSION})')

        return parsed

    def _loadJsonl(self, file_name: str, parse_line: Callable[[object], _T]) -> tuple[_T, ...]:
        data_path = self.area_directory / file_name
        if not data_path.is_file():
            self._mtimes[file_name] = None
            return ()

        self._mtimes[file_name] = data_path.stat().st_mtime_ns
        try:
            # json.dumps(ensure_ascii=False) writes U+0085, U+2028, and U+2029 raw inside strings, and splitlines()
            # splits on each of them. Split on '\n' alone
            lines = data_path.read_text(encoding='utf-8').split('\n')
        except OSError as exc:
            raise _reject(data_path, f'unreadable: {exc}') from exc

        parsed: list[_T] = []
        rejected = 0
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                parsed.append(parse_line(json.loads(line)))
            except ValueError as exc:
                LOG.debug('store.rejected_line', extra={'file': str(data_path), 'line': number, 'reason': str(exc)})
                rejected += 1

        if rejected:
            LOG.warning(
                'store.rejected_lines',
                extra={'file': str(data_path), 'rejected': rejected, 'total': len(lines)},
            )

        return tuple(parsed)

    def _saveJson(self, file_name: str, payload: Mapping[str, object]) -> None:
        self._save(file_name, json.dumps({'format': _FORMAT_VERSION, **payload}, indent=2, ensure_ascii=False) + '\n')

    def _save(self, file_name: str, file_text: str) -> None:
        data_path = self.area_directory / file_name
        current = data_path.stat().st_mtime_ns if data_path.is_file() else None
        if current != self._mtimes.get(file_name):
            raise _rejectConflict(data_path)

        temp_path = data_path.with_name(data_path.name + '.tmp')
        with temp_path.open('w', encoding='utf-8') as handle:
            handle.write(file_text)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(data_path)

        self._mtimes[file_name] = data_path.stat().st_mtime_ns

    def _append(self, file_name: str, rows: Iterable[dict[str, object]]) -> None:
        data_path = self.area_directory / file_name
        with data_path.open('a', encoding='utf-8') as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        self._mtimes[file_name] = data_path.stat().st_mtime_ns


def _parseGoal(raw_id: str, raw_record: object, data_path: Path) -> Goal:
    if not isinstance(raw_record, dict):
        raise _reject(data_path, f'{raw_id}: record must be an object')

    try:
        return Goal(
            id=GoalId(raw_id),
            title=values.enforceString(raw_record.get('title'), 'title'),
            notes=values.enforceOptional(raw_record.get('notes'), values.enforceString, 'notes') or '',
            created=_parseTimestamp(raw_record.get('created'), 'created'),
            completed=values.enforceOptional(raw_record.get('completed'), _parseTimestamp, 'completed'),
            position=values.enforceOptional(raw_record.get('position'), values.enforcePositiveInt, 'position'),
        )
    except ValueError as exc:
        raise _reject(data_path, f'{raw_id}: {exc}') from exc


def _parseTask(raw_id: str, raw_record: object, data_path: Path) -> Task:
    if not isinstance(raw_record, dict):
        raise _reject(data_path, f'{raw_id}: record must be an object')

    try:
        parent = values.enforceOptional(raw_record.get('parent'), values.enforceString, 'parent')
        category = values.enforceOptional(raw_record.get('color'), values.enforceString, 'color')
        goal = values.enforceOptional(raw_record.get('goal'), values.enforceString, 'goal')
        copy_of = values.enforceOptional(raw_record.get('origin'), values.enforceString, 'origin')
        return Task(
            id=TaskId(raw_id),
            title=values.enforceString(raw_record.get('title'), 'title'),
            status=Status(values.enforceString(raw_record.get('status'), 'status')),
            parent=TaskId(parent) if parent is not None else None,
            goal=GoalId(goal) if goal is not None else None,
            blocked_by=tuple(
                TaskId(task_id) for task_id in values.enforceStringList(raw_record.get('blocked_by'), 'blocked_by')
            ),
            notes=values.enforceOptional(raw_record.get('notes'), values.enforceString, 'notes') or '',
            estimate_minutes=values.enforceOptional(
                raw_record.get('estimate_minutes'),
                values.enforcePositiveInt,
                'estimate_minutes',
            ),
            deadline=values.enforceOptional(raw_record.get('deadline'), _parseDate, 'deadline'),
            auto_schedule=values.enforceBool(raw_record.get('auto_schedule'), 'auto_schedule'),
            priority=Priority(values.enforceString(raw_record.get('priority'), 'priority')),
            created=_parseTimestamp(raw_record.get('created'), 'created'),
            completed=values.enforceOptional(raw_record.get('completed'), _parseTimestamp, 'completed'),
            copy_of=RecurringId(copy_of) if copy_of is not None else None,
            category=Category(category) if category is not None else None,
            not_before=values.enforceOptional(raw_record.get('not_before'), _parseTimestamp, 'not_before'),
        )
    except ValueError as exc:
        raise _reject(data_path, f'{raw_id}: {exc}') from exc


def _parseTemplate(raw_id: str, raw_record: object, data_path: Path) -> RecurringTask:
    if not isinstance(raw_record, dict):
        raise _reject(data_path, f'{raw_id}: record must be an object')

    try:
        goal = values.enforceOptional(raw_record.get('goal'), values.enforceString, 'goal')
        template_cadence = _readCadence(raw_record)
        next_due = values.enforceOptional(raw_record.get('next_due'), _parseDate, 'next_due')
        if next_due is not None and not isinstance(template_cadence, IntervalCadence):
            raise ValueError("'next_due' applies to 'every_days' templates only. Calendar dates set their own")
        return RecurringTask(
            id=RecurringId(raw_id),
            title=values.enforceString(raw_record.get('title'), 'title'),
            notes=values.enforceOptional(raw_record.get('notes'), values.enforceString, 'notes') or '',
            estimate_minutes=values.enforceOptional(
                raw_record.get('estimate_minutes'),
                values.enforcePositiveInt,
                'estimate_minutes',
            ),
            auto_schedule=values.enforceBool(raw_record.get('auto_schedule'), 'auto_schedule'),
            priority=Priority(values.enforceString(raw_record.get('priority'), 'priority')),
            goal=GoalId(goal) if goal is not None else None,
            cadence=template_cadence,
            deadline_after_days=values.enforceOptional(
                raw_record.get('deadline_after_days'),
                values.enforceNonNegativeInt,
                'deadline_after_days',
            ),
            # recurring.json records written before 2026-10-16 (8a1ced8) don't have wait_for_completion
            wait_for_completion=values.enforceBool(
                raw_record.get('wait_for_completion', isinstance(template_cadence, IntervalCadence)),
                'wait_for_completion',
            ),
            created=_parseTimestamp(raw_record.get('created'), 'created'),
            clock=values.enforceOptional(raw_record.get('last_added'), _parseTimestamp, 'last_added'),
            next_due=next_due,
        )
    except (ValueError, CadenceError) as exc:
        raise _reject(data_path, f'{raw_id}: {exc}') from exc


def _readCadence(record: Mapping[str, object]) -> Cadence:
    weekdays = values.enforceOptional(record.get('days'), _parseWeekdays, 'days') or frozenset()
    every_days = values.enforceOptional(record.get('every_days'), values.enforcePositiveInt, 'every_days')
    day_of_month = values.enforceOptional(record.get('day_of_month'), values.enforcePositiveInt, 'day_of_month')
    raw_date_of_year = values.enforceOptional(record.get('date_of_year'), values.enforceString, 'date_of_year')
    keys = "'days', 'every_days', 'day_of_month' or 'date_of_year'"
    given = [bool(weekdays), every_days is not None, day_of_month is not None, raw_date_of_year is not None]
    if sum(given) > 1:
        raise ValueError(f'only one of {keys} may be set')

    if weekdays:
        return WeekdayCadence(days=weekdays)
    if every_days is not None:
        return IntervalCadence(every_days=every_days)
    if day_of_month is not None:
        return cadence.buildMonthlyCadence(day_of_month)
    if raw_date_of_year is not None:
        return cadence.parseDateOfYear(raw_date_of_year)
    raise ValueError(f'one of {keys} must be set')


def _parseStep(raw_id: str, raw_record: object, data_path: Path) -> RecurringStep:
    if not isinstance(raw_record, dict):
        raise _reject(data_path, f'{raw_id}: record must be an object')

    try:
        parent = values.enforceOptional(raw_record.get('parent'), values.enforceString, 'parent')
        return RecurringStep(
            id=StepId(raw_id),
            template=RecurringId(values.enforceString(raw_record.get('template'), 'template')),
            parent=StepId(parent) if parent is not None else None,
            title=values.enforceString(raw_record.get('title'), 'title'),
            estimate_minutes=values.enforceOptional(
                raw_record.get('estimate_minutes'),
                values.enforcePositiveInt,
                'estimate_minutes',
            ),
            auto_schedule=values.enforceBool(raw_record.get('auto_schedule'), 'auto_schedule'),
            created=_parseTimestamp(raw_record.get('created'), 'created'),
        )
    except ValueError as exc:
        raise _reject(data_path, f'{raw_id}: {exc}') from exc


def _parseFixed(raw_record: object, data_path: Path) -> FixedEvent:
    if not isinstance(raw_record, dict):
        raise _reject(data_path, 'fixed event must be an object')

    try:
        event = FixedEvent(
            title=values.enforceString(raw_record.get('title'), 'title'),
            start=_parseTimestamp(raw_record.get('start'), 'start'),
            end=_parseTimestamp(raw_record.get('end'), 'end'),
        )
    except ValueError as exc:
        raise _reject(data_path, f'fixed event: {exc}') from exc

    if event.end <= event.start:
        raise _reject(data_path, f'fixed event {event.title!r} ends before it starts')

    return event


def _parseBlock(raw_record: object) -> PlanBlock:
    if not isinstance(raw_record, dict):
        raise ValueError('block must be an object')

    block = PlanBlock(
        task=TaskId(values.enforceString(raw_record.get('task'), 'task')),
        start=_parseTimestamp(raw_record.get('start'), 'start'),
        end=_parseTimestamp(raw_record.get('end'), 'end'),
        chunk_number=values.enforcePositiveInt(raw_record.get('chunk'), 'chunk'),
        chunk_count=values.enforcePositiveInt(raw_record.get('chunks'), 'chunks'),
    )
    if block.end <= block.start:
        raise ValueError(f'block for {block.task} ends before it starts')

    return block


def _parseUnplaced(raw_record: object) -> Unplaced:
    if not isinstance(raw_record, dict):
        raise ValueError('unplaced entry must be an object')
    return Unplaced(
        task=TaskId(values.enforceString(raw_record.get('task'), 'task')),
        reason=Reason(values.enforceString(raw_record.get('reason'), 'reason')),
    )


def _parseEvent(raw_record: object) -> LoggedEvent:
    if not isinstance(raw_record, dict):
        raise ValueError('event must be an object')

    kind = EventKind(values.enforceString(raw_record.get('kind'), 'kind'))
    task_text = values.enforceOptional(raw_record.get('task'), values.enforceString, 'task')
    task = TaskId(task_text) if task_text is not None else None
    match kind:
        case EventKind.DID:
            start = _parseTimestamp(raw_record.get('start'), 'start')
            end = _parseTimestamp(raw_record.get('end'), 'end')
            if end <= start:
                raise ValueError('event ends before it starts')
            return DidEvent(
                id=EventId(values.enforceString(raw_record.get('id'), 'id')),
                written_at=_parseTimestamp(raw_record.get('at'), 'at'),
                start=start,
                end=end,
                note=values.enforceOptional(raw_record.get('note'), values.enforceString, 'note') or '',
                task=task,
                source=EventSource(values.enforceString(raw_record.get('source'), 'source')),
            )
        case EventKind.ACK:
            if task is None:
                raise ValueError('an ack must name a task')
            return AckEvent(
                id=EventId(values.enforceString(raw_record.get('id'), 'id')),
                written_at=_parseTimestamp(raw_record.get('at'), 'at'),
                task=task,
            )


def _serializeGoal(goal: Goal) -> dict[str, object]:
    return {
        'title': goal.title,
        'notes': goal.notes,
        'created': goal.created.isoformat(),
        'completed': goal.completed.isoformat() if goal.completed else None,
        'position': goal.position,
    }


def _serializeTask(task: Task) -> dict[str, object]:
    return {
        'title': task.title,
        'status': task.status.value,
        'parent': task.parent,
        'goal': task.goal,
        'blocked_by': list(task.blocked_by),
        'notes': task.notes,
        'estimate_minutes': task.estimate_minutes,
        'deadline': task.deadline.isoformat() if task.deadline else None,
        'auto_schedule': task.auto_schedule,
        'priority': task.priority.value,
        'created': task.created.isoformat(),
        'completed': task.completed.isoformat() if task.completed else None,
        'origin': task.copy_of,
        'color': task.category,
        'not_before': task.not_before.isoformat() if task.not_before else None,
    }


def _serializeTemplate(template: RecurringTask) -> dict[str, object]:
    return {
        'title': template.title,
        'notes': template.notes,
        'estimate_minutes': template.estimate_minutes,
        'auto_schedule': template.auto_schedule,
        'priority': template.priority.value,
        'goal': template.goal,
        **_serializeCadence(template.cadence),
        'deadline_after_days': template.deadline_after_days,
        'wait_for_completion': template.wait_for_completion,
        'created': template.created.isoformat(),
        'last_added': template.clock.isoformat() if template.clock else None,
        'next_due': template.next_due.isoformat() if template.next_due else None,
    }


def _serializeCadence(template_cadence: Cadence) -> dict[str, object]:
    unused: dict[str, object] = {'days': [], 'every_days': None, 'day_of_month': None, 'date_of_year': None}
    match template_cadence:
        case WeekdayCadence(days=days):
            return {**unused, 'days': [day.value for day in WEEKDAYS if day in days]}
        case IntervalCadence(every_days=every_days):
            return {**unused, 'every_days': every_days}
        case MonthlyCadence(day=day_of_month):
            return {**unused, 'day_of_month': day_of_month}
        case YearlyCadence() as yearly:
            return {**unused, 'date_of_year': cadence.formatDateOfYear(yearly)}


def _serializeStep(step: RecurringStep) -> dict[str, object]:
    return {
        'template': step.template,
        'parent': step.parent,
        'title': step.title,
        'estimate_minutes': step.estimate_minutes,
        'auto_schedule': step.auto_schedule,
        'created': step.created.isoformat(),
    }


def _serializeBlock(block: PlanBlock) -> dict[str, object]:
    return {
        'task': block.task,
        'start': block.start.isoformat(),
        'end': block.end.isoformat(),
        'chunk': block.chunk_number,
        'chunks': block.chunk_count,
    }


def _serializeEvent(event: LoggedEvent) -> dict[str, object]:
    match event:
        case DidEvent():
            return {
                'id': event.id,
                'kind': EventKind.DID.value,
                'at': event.written_at.isoformat(),
                'start': event.start.isoformat(),
                'end': event.end.isoformat(),
                'note': event.note,
                'task': event.task,
                'source': event.source.value,
            }
        case AckEvent():
            return {'id': event.id, 'kind': EventKind.ACK.value, 'at': event.written_at.isoformat(), 'task': event.task}


def _parseTimestamp(value: object, name: str) -> datetime:
    raw_timestamp = values.enforceString(value, name)
    try:
        timestamp = datetime.fromisoformat(raw_timestamp)
    except ValueError as exc:
        raise ValueError(f'{name}: {raw_timestamp!r} is not an ISO-8601 timestamp') from exc
    if timestamp.tzinfo is None:
        raise ValueError(f'{name}: {raw_timestamp!r} has no timezone')
    return timestamp.astimezone(UTC)


def _parseDate(value: object, name: str) -> date:
    raw_date = values.enforceString(value, name)
    try:
        return date.fromisoformat(raw_date)
    except ValueError as exc:
        raise ValueError(f'{name}: {raw_date!r} is not a YYYY-MM-DD date') from exc


def _parseWeekdays(value: object, name: str) -> frozenset[Weekday]:
    try:
        return frozenset(Weekday(day_name) for day_name in values.enforceStringList(value, name))
    except ValueError as exc:
        raise ValueError(f'{name} entries must be one of {", ".join(day.value for day in WEEKDAYS)}') from exc


def _reject(data_path: Path, reason: str) -> StoreError:
    LOG.warning('store.rejected', extra={'file': str(data_path), 'reason': reason})
    return StoreError(f'{data_path}: {reason}')


def _rejectConflict(data_path: Path) -> StoreConflictError:
    LOG.warning('store.conflict', extra={'file': str(data_path)})
    return StoreConflictError(f'{data_path} changed on disk after it was loaded. Reload and retry')


### vocabulary #########################################################################


@dataclass(frozen=True)
class _ParsedRecords:
    mtime_ns: int
    records: tuple[object, ...]


_T = TypeVar('_T')
