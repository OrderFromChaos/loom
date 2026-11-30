"""Materialize recurring templates into real tasks, on calendar dates or by interval.

The clock of a template is the time in last_added. wait_for_completion applies to each kind of cadence:

    waits      one copy at most is open. An interval counts from the later of the
               last completion and the last spawn (shaving: you only shave once)
    stacks     each occurrence of the last _CATCHUP_DAYS days spawns a copy, whether
               copies are open or not. An interval keeps a fixed rhythm (dishes: a
               pile of copies shows how far behind you are)
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum

from loom import cadence, config, graph, store
from loom.config import CONFIG
from loom.vocabulary import (
    AnchoredCadence,
    Area,
    IntervalCadence,
    MonthlyCadence,
    RecurringId,
    RecurringStep,
    RecurringTask,
    Status,
    StepId,
    StepIndex,
    Task,
    TaskId,
    TemplateNotFoundError,
    WeekdayCadence,
    YearlyCadence,
)


_CATCHUP_DAYS = 31

LOG = logging.getLogger('loom')


def spawnDueCopies(area: Area, now: datetime) -> int:
    """
    Raises:
        StoreError: tasks.json, recurring.json, or recurring_steps.json can't be read or parsed, or tasks.json or
            recurring.json changed on disk during the call.
    """
    area_store = store.openStore(area)
    templates = area_store.loadTemplates()
    if not templates:
        return 0

    tasks = area_store.loadTasks()
    steps = area_store.loadSteps()
    today = config.computeLocalDate(now)
    done_dates = collectLastDoneDates(tasks)
    open_counts = countOpenCopies(tasks)

    updated = dict(templates)
    spawned = 0
    for template in templates.values():
        clock = _TemplateClock(template, done_dates.get(template.id))
        occurrences = clock.listOwed(today, open_copy=open_counts[template.id] > 0)
        if not occurrences:
            continue
        for occurrence in occurrences:
            tasks.update((task.id, task) for task in buildCopy(template, steps, now, occurrence))
            spawned += 1
        updated[template.id] = replace(
            template,
            last_added=clock.computeClockAfterSpawn(occurrences[-1], now),
            next_due=None,
        )

    if spawned:
        area_store.saveTasks(tasks)
        area_store.saveTemplates(updated)
        LOG.info('recurring.spawned', extra={'area': area, 'count': spawned})

    return spawned


def collectLastDoneDates(tasks: Mapping[TaskId, Task]) -> dict[RecurringId, date]:
    done: dict[RecurringId, date] = {}
    for task in tasks.values():
        if task.origin is None or task.completed is None:
            continue
        when = config.computeLocalDate(task.completed)
        if task.origin not in done or when > done[task.origin]:
            done[task.origin] = when
    return done


def countOpenCopies(tasks: Mapping[TaskId, Task]) -> Counter[RecurringId]:
    return Counter(task.origin for task in tasks.values() if task.origin is not None and graph.stillOpen(task))


def listOwedOccurrences(
    template: RecurringTask,
    today: date,
    *,
    last_done: date | None,
    open_copy: bool,
) -> tuple[date, ...]:
    return _TemplateClock(template, last_done).listOwed(today, open_copy=open_copy)


def _listIntervalOccurrences(every_days: int, start: date | None, today: date) -> tuple[date, ...]:
    if start is None:
        return (today,)
    owed = []
    day = start + timedelta(days=every_days)
    while day <= today:
        owed.append(day)
        day += timedelta(days=every_days)
    return tuple(owed)


def _listAnchoredOccurrences(anchored: AnchoredCadence, start: date, today: date) -> tuple[date, ...]:
    owed = []
    day = start + timedelta(days=1)
    while day <= today:
        if cadence.dueOn(anchored, day):
            owed.append(day)
        day += timedelta(days=1)
    return tuple(owed)


def buildCopy(
    template: RecurringTask,
    steps: Mapping[StepId, RecurringStep],
    now: datetime,
    occurrence: date,
) -> tuple[Task, ...]:
    root = _buildRootCopy(template, now, occurrence)
    children = groupStepsByParent(steps, template.id)
    spawned = [root]
    stack = [(step, root.id) for step in reversed(children.get(None, ()))]
    seen: set[StepId] = set()
    while stack:
        step, parent_task = stack.pop()
        if step.id in seen:
            continue
        seen.add(step.id)
        task = Task(
            id=store.generateTaskId(),
            title=step.title,
            status=Status.TODO,
            parent=parent_task,
            goal=None,
            blocked_by=(),
            notes='',
            estimate_minutes=step.estimate_minutes,
            deadline=None,
            auto_schedule=step.auto_schedule,
            priority=template.priority,
            created=now + timedelta(microseconds=len(spawned)),
            completed=None,
        )
        spawned.append(task)
        stack.extend((child, task.id) for child in reversed(children.get(step.id, ())))

    return tuple(spawned)


def _buildRootCopy(template: RecurringTask, now: datetime, occurrence: date) -> Task:
    deadline = None
    if template.deadline_after_days is not None:
        deadline = occurrence + timedelta(days=template.deadline_after_days)

    return Task(
        id=store.generateTaskId(),
        title=template.title,
        status=Status.TODO,
        parent=None,
        goal=template.goal,
        blocked_by=(),
        notes=template.notes,
        estimate_minutes=template.estimate_minutes,
        deadline=deadline,
        auto_schedule=template.auto_schedule,
        priority=template.priority,
        created=now,
        completed=None,
        origin=template.id,
    )


def groupStepsByParent(
    steps: Mapping[StepId, RecurringStep],
    template_id: RecurringId,
) -> StepIndex:
    grouped: dict[StepId | None, list[RecurringStep]] = {}
    for step in steps.values():
        if step.template == template_id:
            grouped.setdefault(step.parent, []).append(step)
    return {parent: tuple(sorted(group, key=lambda step: (step.created, step.id))) for parent, group in grouped.items()}


def pullAhead(area: Area, template_id: RecurringId, now: datetime) -> TaskId:
    """
    Returns:
        The id of the root task of the copy.

    Raises:
        TemplateNotFoundError: the template doesn't exist.
        StoreError: a data file can't be read or parsed, or changed on disk during the call.
    """
    area_store = store.openStore(area)
    templates = area_store.loadTemplates()
    template = templates.get(template_id)
    if template is None:
        raise TemplateNotFoundError(template_id)

    tasks = area_store.loadTasks()
    copy = buildCopy(template, area_store.loadSteps(), now, config.computeLocalDate(now))
    tasks.update((task.id, task) for task in copy)
    templates[template.id] = replace(template, last_added=now, next_due=None)
    area_store.saveTasks(tasks)
    area_store.saveTemplates(templates)

    return copy[0].id


def delayToNow(area: Area, template_id: RecurringId, now: datetime) -> None:
    """
    Raises:
        TemplateNotFoundError: the template doesn't exist.
        StoreError: a data file can't be read or parsed, or changed on disk during the call.
    """
    area_store = store.openStore(area)
    templates = area_store.loadTemplates()
    template = templates.get(template_id)
    if template is None:
        raise TemplateNotFoundError(template_id)

    tasks = area_store.loadTasks()
    area_store.saveTasks(_mergeOpenCopies(template, tasks, now))
    templates[template.id] = replace(template, last_added=now, next_due=None)
    area_store.saveTemplates(templates)


def _mergeOpenCopies(template: RecurringTask, tasks: Mapping[TaskId, Task], now: datetime) -> dict[TaskId, Task]:
    copies = sorted(
        (task for task in tasks.values() if task.origin == template.id and graph.stillOpen(task)),
        key=lambda task: (task.created, task.id),
    )
    if not copies:
        return dict(tasks)

    doomed: set[TaskId] = set()
    for older in copies[:-1]:
        doomed |= graph.collectSubtreeIds(older.id, tasks)

    merged = {}
    for task_id, task in tasks.items():
        if task_id in doomed:
            continue
        if any(dependency in doomed for dependency in task.blocked_by):
            kept = tuple(dependency for dependency in task.blocked_by if dependency not in doomed)
            task = replace(task, blocked_by=kept)
        merged[task_id] = task

    survivor = copies[-1]
    deadline = None
    if template.deadline_after_days is not None:
        deadline = config.computeLocalDate(now) + timedelta(days=template.deadline_after_days)
    merged[survivor.id] = replace(merged[survivor.id], deadline=deadline)
    return merged


def collectStepSubtreeIds(root: StepId, steps: Mapping[StepId, RecurringStep]) -> frozenset[StepId]:
    children: dict[StepId, list[StepId]] = {}
    for step in steps.values():
        if step.parent is not None:
            children.setdefault(step.parent, []).append(step.id)

    found: set[StepId] = set()
    stack = [root]
    while stack:
        step_id = stack.pop()
        if step_id in found:
            continue
        found.add(step_id)
        stack.extend(children.get(step_id, ()))

    return frozenset(found)


def computeNextDue(template: RecurringTask, last_done: date | None, *, open_copy: bool) -> date | None:
    today = config.computeLocalDate(datetime.now(UTC))
    return _TemplateClock(template, last_done).computeNextDue(today, open_copy=open_copy)


### vocabulary #########################################################################


class _Rhythm(Enum):
    # an interval that doesn't wait. The copies land on a fixed grid of dates, and a late spawn doesn't move the grid
    FIXED = 'fixed'
    # the clock restarts at each spawn
    RESTARTS = 'restarts'


@dataclass(frozen=True)
class _TemplateClock:
    template: RecurringTask
    last_done: date | None

    def listOwed(self, today: date, *, open_copy: bool) -> tuple[date, ...]:
        owed = self._listOccurrences(today)
        if self.template.wait_for_completion:
            return () if open_copy else self._pickWaitingOccurrence(owed)
        floor = today - timedelta(days=_CATCHUP_DAYS)
        return tuple(day for day in owed if day > floor)

    def computeNextDue(self, today: date, *, open_copy: bool) -> date | None:
        if self.template.next_due is not None:
            return self.template.next_due
        match self.template.cadence:
            case IntervalCadence(every_days=every_days):
                start = self._computeIntervalStart(every_days)
                if self.template.wait_for_completion and open_copy:
                    start = max(start, today) if start is not None else today
                return start + timedelta(days=every_days) if start is not None else None
            case (WeekdayCadence() | MonthlyCadence() | YearlyCadence()) as anchored:
                return cadence.findNextAnchorDay(anchored, today)

    def computeClockAfterSpawn(self, last_occurrence: date, now: datetime) -> datetime:
        match self._findRhythm():
            case _Rhythm.FIXED:
                return datetime.combine(last_occurrence, time(0), tzinfo=CONFIG.timezone).astimezone(UTC)
            case _Rhythm.RESTARTS:
                return now

    def _listOccurrences(self, today: date) -> tuple[date, ...]:
        match self.template.cadence:
            case IntervalCadence(every_days=every_days):
                return _listIntervalOccurrences(every_days, self._computeIntervalStart(every_days), today)
            case (WeekdayCadence() | MonthlyCadence() | YearlyCadence()) as anchored:
                start = self._computeLastClockDate()
                if start is None:
                    start = config.computeLocalDate(self.template.created) - timedelta(days=1)
                return _listAnchoredOccurrences(anchored, start, today)

    def _computeIntervalStart(self, every_days: int) -> date | None:
        if self.template.next_due is not None:
            # the hand-set date is the first occurrence. Count from one interval before that date
            return self.template.next_due - timedelta(days=every_days)
        return self._computeLastClockDate()

    def _computeLastClockDate(self) -> date | None:
        known = []
        if self.template.last_added is not None:
            known.append(config.computeLocalDate(self.template.last_added))
        if self.template.wait_for_completion and self.last_done is not None:
            known.append(self.last_done)
        return max(known, default=None)

    def _pickWaitingOccurrence(self, owed: tuple[date, ...]) -> tuple[date, ...]:
        match self.template.cadence:
            case IntervalCadence():
                return owed[:1]
            case WeekdayCadence() | MonthlyCadence() | YearlyCadence():
                return owed[-1:]

    def _findRhythm(self) -> _Rhythm:
        if isinstance(self.template.cadence, IntervalCadence) and not self.template.wait_for_completion:
            return _Rhythm.FIXED
        return _Rhythm.RESTARTS
