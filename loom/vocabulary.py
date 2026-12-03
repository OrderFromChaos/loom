"""Define the types that the loom modules share.

A datetime is timezone-aware and in UTC. A date, a WeeklyWindow time, and a WebConfig time are local wall-clock values
in the configured timezone.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum
from pathlib import Path
from typing import NewType
from zoneinfo import ZoneInfo


TaskId = NewType('TaskId', str)
GoalId = NewType('GoalId', str)
EventId = NewType('EventId', str)
RecurringId = NewType('RecurringId', str)
StepId = NewType('StepId', str)
Color = NewType('Color', str)
Category = NewType('Category', str)
Area = NewType('Area', str)
FoldKey = NewType('FoldKey', str)  # `tasks_page` renders the key as the data-fold attribute of a fold

# fmt: off
MONTH_NAMES = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
# fmt: on
MINUTES_PER_HOUR = 60
MINUTES_PER_DAY = 24 * MINUTES_PER_HOUR


class Weekday(Enum):
    MON = 'Mon'
    TUE = 'Tue'
    WED = 'Wed'
    THU = 'Thu'
    FRI = 'Fri'
    SAT = 'Sat'
    SUN = 'Sun'

    @classmethod
    def findForDate(cls, day: date) -> Weekday:
        return WEEKDAYS[day.weekday()]


WEEKDAYS = tuple(Weekday)


class Status(Enum):
    TODO = 'todo'
    IN_PROGRESS = 'in-progress'
    BLOCKED = 'blocked'
    DONE = 'done'
    DROPPED = 'dropped'


class Priority(Enum):
    HIGH = 'high'
    MEDIUM = 'medium'
    LOW = 'low'

    def computeSortRank(self) -> int:
        match self:
            case Priority.HIGH:
                return 0
            case Priority.MEDIUM:
                return 1
            case Priority.LOW:
                return 2


class Reason(Enum):
    NO_ESTIMATE = 'no-estimate'
    DEPENDENCY_BLOCKED = 'dependency-blocked'
    NO_ROOM = 'no-room'
    MISSES_DEADLINE = 'misses-deadline'


class TaskOrder(Enum):
    DEADLINE = 'deadline'
    SHORTEST = 'shortest-first'


class EventKind(Enum):
    DID = 'did'
    ACK = 'ack'


class EventSource(Enum):
    MANUAL = 'manual'
    ACTIVITYWATCH = 'activitywatch'


@dataclass(frozen=True)
class Goal:
    id: GoalId
    title: str
    notes: str
    created: datetime
    completed: datetime | None
    position: int | None = None


@dataclass(frozen=True)
class Task:
    id: TaskId
    title: str
    status: Status
    parent: TaskId | None
    goal: GoalId | None
    blocked_by: tuple[TaskId, ...]
    notes: str
    estimate_minutes: int | None
    deadline: date | None  # the task is due at the end of this local calendar day
    auto_schedule: bool
    priority: Priority
    created: datetime
    completed: datetime | None
    copy_of: RecurringId | None = None
    category: Category | None = None
    not_before: datetime | None = None


ChildIndex = dict[TaskId | None, tuple[Task, ...]]


@dataclass(frozen=True)
class Preferences:
    order: TaskOrder


@dataclass(frozen=True)
class WeekdayCadence:
    days: frozenset[Weekday]


@dataclass(frozen=True)
class IntervalCadence:
    every_days: int


@dataclass(frozen=True)
class MonthlyCadence:
    day: int


@dataclass(frozen=True)
class YearlyCadence:
    month: int
    day: int


AnchoredCadence = WeekdayCadence | MonthlyCadence | YearlyCadence
Cadence = IntervalCadence | AnchoredCadence


@dataclass(frozen=True)
class RecurringTask:
    id: RecurringId
    title: str
    notes: str
    estimate_minutes: int | None
    auto_schedule: bool
    priority: Priority
    goal: GoalId | None
    cadence: Cadence
    deadline_after_days: int | None
    wait_for_completion: bool
    created: datetime
    clock: datetime | None
    next_due: date | None = None


@dataclass(frozen=True)
class RecurringStep:
    id: StepId
    template: RecurringId
    parent: StepId | None
    title: str
    estimate_minutes: int | None
    auto_schedule: bool
    created: datetime


StepIndex = dict[StepId | None, tuple[RecurringStep, ...]]


@dataclass(frozen=True)
class FixedEvent:
    title: str
    start: datetime
    end: datetime


@dataclass(frozen=True)
class DidEvent:
    id: EventId
    written_at: datetime
    start: datetime
    end: datetime
    note: str
    task: TaskId | None
    source: EventSource


@dataclass(frozen=True)
class AckEvent:
    id: EventId
    written_at: datetime
    task: TaskId


LoggedEvent = DidEvent | AckEvent


@dataclass(frozen=True)
class PlanBlock:
    task: TaskId
    start: datetime
    end: datetime
    chunk_number: int
    chunk_count: int


@dataclass(frozen=True)
class Unplaced:
    task: TaskId
    reason: Reason


@dataclass(frozen=True)
class Plan:
    generated: datetime
    blocks: tuple[PlanBlock, ...]
    unplaced: tuple[Unplaced, ...]
    at_risk: tuple[TaskId, ...] = ()


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Selection:
    candidates: tuple[Task, ...]
    rejected: tuple[Unplaced, ...]


@dataclass(frozen=True)
class Placement:
    blocks: tuple[PlanBlock, ...]
    unplaced: tuple[Unplaced, ...]


@dataclass(frozen=True)
class TasksByBucket:
    at_risk: tuple[Task, ...]
    quickest: tuple[Task, ...]
    not_yet: tuple[Task, ...]
    unestimated: tuple[Task, ...]

    def listPlacementQueue(self) -> tuple[Task, ...]:
        return (*self.at_risk, *self.quickest, *self.not_yet)


@dataclass(frozen=True)
class OrderedPlacement:
    placement: Placement
    at_risk: frozenset[TaskId]


@dataclass(frozen=True)
class WeeklyWindow:
    days: frozenset[Weekday]
    start: time
    end: time


@dataclass(frozen=True)
class CategoryRule:
    pattern: re.Pattern[str]
    category: Category


@dataclass(frozen=True)
class SchedulerConfig:
    min_chunk_minutes: int
    max_chunk_minutes: int
    stale_grace_minutes: int


@dataclass(frozen=True)
class WebConfig:
    port: int
    day_start: time
    day_end: time
    scroll_start: time

    def computeGridStartMinute(self) -> int:
        return self.day_start.hour * MINUTES_PER_HOUR + self.day_start.minute

    def computeGridEndMinute(self) -> int:
        end = self.day_end.hour * MINUTES_PER_HOUR + self.day_end.minute
        return end if end > self.computeGridStartMinute() else end + MINUTES_PER_DAY

    def computeScrollMinute(self) -> int:
        scroll = self.scroll_start.hour * MINUTES_PER_HOUR + self.scroll_start.minute
        return scroll if scroll >= self.computeGridStartMinute() else scroll + MINUTES_PER_DAY


@dataclass(frozen=True)
class AreaConfig:
    windows: tuple[WeeklyWindow, ...]
    color: Color
    finished: date | None
    hidden: bool
    auto_spawn: bool


@dataclass(frozen=True)
class Config:
    timezone: ZoneInfo
    data_root: Path
    horizon_days: int
    scheduler: SchedulerConfig
    web: WebConfig
    areas: Mapping[Area, AreaConfig]
    palette: Mapping[Category, Color]
    categories: tuple[CategoryRule, ...]


@dataclass(frozen=True)
class DeadlineEntry:
    task: Task
    goal: Goal | None
    days_remaining: int
    dependency_blocked: bool
    minutes_planned: int


class ConfigError(RuntimeError):
    pass


class InvalidSettingError(RuntimeError):
    pass


class StoreError(RuntimeError):
    pass


class StoreConflictError(StoreError):
    pass


class CadenceError(RuntimeError):
    pass


class TemplateNotFoundError(RuntimeError):
    pass
