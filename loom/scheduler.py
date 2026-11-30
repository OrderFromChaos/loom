"""Choose the tasks to schedule, and place the tasks into free time.

Placement is greedy and deterministic.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from loom import config, graph, store, timemap
from loom.vocabulary import (
    Area,
    OrderedPlacement,
    Placement,
    Plan,
    PlanBlock,
    Reason,
    Selection,
    Slot,
    Status,
    Task,
    TaskId,
    TaskOrder,
    TasksByBucket,
    Unplaced,
)


LOG = logging.getLogger('loom')


def runPlan(area: Area, now: datetime) -> Plan:
    """
    Raises:
        StoreError: a data file of the area can't be read or parsed, or plan.json changed on disk during the run.
    """
    area_store = store.openStore(area)
    tasks = area_store.loadTasks()
    fixed = area_store.loadFixed()

    previous = area_store.loadPlan()
    if previous is not None:
        area_store.retireBlocks([block for block in previous.blocks if block.end <= now], now)

    order = area_store.loadPreferences().order
    selection = selectCandidates(tasks, order)
    slots = timemap.computeFreeSlots(area, fixed, now, config.CONFIG.horizon_days)
    horizon_end = now + timedelta(days=config.CONFIG.horizon_days)
    in_reach = tuple(task for task in selection.candidates if task.not_before is None or task.not_before < horizon_end)
    ordered = placeInOrder(in_reach, tuple(slots), order=order, now=now)
    placement = ordered.placement

    plan = Plan(
        generated=now,
        blocks=placement.blocks,
        unplaced=selection.rejected + placement.unplaced,
        at_risk=tuple(sorted(ordered.at_risk)),
    )
    area_store.savePlan(plan)
    LOG.info(
        'plan.generated',
        extra={'area': area, 'blocks': len(plan.blocks), 'unplaced': len(plan.unplaced)},
    )
    return plan


def selectCandidates(tasks: Mapping[TaskId, Task], order: TaskOrder) -> Selection:
    blocked = graph.collectDependencyBlockedIds(tasks)

    candidates = []
    rejected = []
    for task in sorted(tasks.values(), key=lambda task: _computeSchedulingKey(task, order)):
        if not task.auto_schedule or task.status not in (Status.TODO, Status.IN_PROGRESS):
            continue
        if task.id in blocked:
            rejected.append(Unplaced(task=task.id, reason=Reason.DEPENDENCY_BLOCKED))
        elif task.estimate_minutes is None:
            rejected.append(Unplaced(task=task.id, reason=Reason.NO_ESTIMATE))
        else:
            candidates.append(task)

    return Selection(candidates=tuple(candidates), rejected=tuple(rejected))


def _computeSchedulingKey(task: Task, order: TaskOrder) -> _SchedulingKey:
    return (
        task.deadline is None,
        task.deadline or date.max,
        _computeOrderMinutes(task, order),
        task.priority.computeSortRank(),
        task.created,
        task.id,
    )


def _computeOrderMinutes(task: Task, order: TaskOrder) -> int:
    match order:
        case TaskOrder.DEADLINE:
            return 0
        case TaskOrder.SHORTEST:
            return task.estimate_minutes if task.estimate_minutes is not None else sys.maxsize


def placeInOrder(
    candidates: tuple[Task, ...],
    slots: tuple[Slot, ...],
    *,
    order: TaskOrder,
    now: datetime,
) -> OrderedPlacement:
    match order:
        case TaskOrder.DEADLINE:
            return OrderedPlacement(placement=placeTasks(candidates, slots), at_risk=frozenset())
        case TaskOrder.SHORTEST:
            return _placeByBuckets(candidates, slots, now)


def placeTasks(candidates: Iterable[Task], slots: Iterable[Slot]) -> Placement:
    free = tuple(sorted(slots, key=lambda slot: slot.start))

    placed: list[PlanBlock] = []
    unplaced: list[Unplaced] = []
    for task in candidates:
        fit = _fitTask(task, free)
        if fit is None:
            reason = Reason.MISSES_DEADLINE if task.deadline is not None else Reason.NO_ROOM
            unplaced.append(Unplaced(task=task.id, reason=reason))
        else:
            placed.extend(fit.blocks)
            free = fit.free_after

    placed.sort(key=lambda block: (block.start, block.task))
    return Placement(blocks=tuple(placed), unplaced=tuple(unplaced))


def _fitTask(task: Task, free: tuple[Slot, ...]) -> _Fit | None:
    remaining = task.estimate_minutes
    if remaining is None:
        return None

    cutoff = _computeDeadlineCutoff(task.deadline) if task.deadline is not None else None
    min_chunk = config.CONFIG.scheduler.min_chunk_minutes
    max_chunk = config.CONFIG.scheduler.max_chunk_minutes
    pieces: list[Slot] = []
    for slot in free:
        usable = _clipSlot(slot, task.not_before, cutoff)
        while remaining > 0 and usable is not None:
            chunk = min(remaining, (usable.end - usable.start) // timedelta(minutes=1), max_chunk)
            if chunk < min_chunk and chunk < remaining:
                break
            piece = Slot(start=usable.start, end=usable.start + timedelta(minutes=chunk))
            pieces.append(piece)
            remaining -= chunk
            usable = Slot(start=piece.end, end=usable.end) if piece.end < usable.end else None

    if remaining > 0:
        return None

    blocks = tuple(
        PlanBlock(task=task.id, start=piece.start, end=piece.end, chunk_number=number, chunk_count=len(pieces))
        for number, piece in enumerate(pieces, start=1)
    )
    return _Fit(blocks=blocks, free_after=timemap.subtractSlots(free, pieces))


def _clipSlot(slot: Slot, not_before: datetime | None, cutoff: datetime | None) -> Slot | None:
    start = max(slot.start, not_before) if not_before is not None else slot.start
    end = min(slot.end, cutoff) if cutoff is not None else slot.end
    return Slot(start=start, end=end) if start < end else None


def _computeDeadlineCutoff(deadline: date) -> datetime:
    day_after = datetime.combine(deadline + timedelta(days=1), time(0), tzinfo=config.CONFIG.timezone)
    return day_after.astimezone(UTC)


def _placeByBuckets(candidates: tuple[Task, ...], slots: tuple[Slot, ...], now: datetime) -> OrderedPlacement:
    """When tasks are placed shortest first, a long task with a near deadline can be left unplaced. The set grows after
    each pass that doesn't return, so the loop ends after len(candidates) + 1 passes at most.
    """
    at_risk: frozenset[TaskId] = frozenset()
    while True:
        queue = sortIntoBuckets(candidates, at_risk, now).listPlacementQueue()
        placement = placeTasks(queue, slots)
        missed = {entry.task for entry in placement.unplaced if entry.reason is Reason.MISSES_DEADLINE}
        if missed <= at_risk:
            return OrderedPlacement(placement=placement, at_risk=at_risk)
        at_risk |= missed


def sortIntoBuckets(tasks: Iterable[Task], at_risk: frozenset[TaskId], now: datetime) -> TasksByBucket:
    """at_risk is tested before not_yet, because a deadline can be missed for a task with a not_before too."""
    risky, quickest, not_yet, unestimated = [], [], [], []
    for task in tasks:
        if task.estimate_minutes is None:
            unestimated.append(task)
        elif task.id in at_risk:
            risky.append(task)
        elif graph.notYetDoable(task, now):
            not_yet.append(task)
        else:
            quickest.append(task)

    return TasksByBucket(
        at_risk=tuple(sorted(risky, key=lambda task: _computeSchedulingKey(task, TaskOrder.DEADLINE))),
        quickest=tuple(sorted(quickest, key=lambda task: _computeSchedulingKey(task, TaskOrder.SHORTEST))),
        not_yet=tuple(sorted(not_yet, key=lambda task: (task.not_before or now, task.id))),
        unestimated=tuple(unestimated),
    )


### vocabulary #########################################################################


# sorted() compares keys with <, and < raises TypeError on a dataclass without order=True. Keep the key a tuple
_SchedulingKey = tuple[bool, date, int, int, datetime, TaskId]


@dataclass(frozen=True)
class _Fit:
    blocks: tuple[PlanBlock, ...]
    free_after: tuple[Slot, ...]
