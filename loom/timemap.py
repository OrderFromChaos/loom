"""Expand the weekly windows of an area into free UTC slots."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from loom import config
from loom.vocabulary import Area, FixedEvent, Slot, Weekday


def computeFreeSlots(
    area: Area,
    fixed: Iterable[FixedEvent],
    now: datetime,
    horizon_days: int,
) -> tuple[Slot, ...]:
    timezone = config.CONFIG.timezone
    first_day = now.astimezone(timezone).date()
    leading_edge = _ceilToStep(now)

    expanded = []
    for day_offset in range(horizon_days + 1):
        day = first_day + timedelta(days=day_offset)
        for window in config.CONFIG.areas[area].windows:
            if Weekday.findForDate(day) not in window.days:
                continue
            start = datetime.combine(day, window.start, tzinfo=timezone).astimezone(UTC)
            end = datetime.combine(day, window.end, tzinfo=timezone).astimezone(UTC)
            if end <= leading_edge:
                continue
            expanded.append(Slot(start=max(start, leading_edge), end=end))

    return subtractSlots(_mergeOverlappingSlots(expanded), [Slot(start=event.start, end=event.end) for event in fixed])


def _mergeOverlappingSlots(slots: Iterable[Slot]) -> tuple[Slot, ...]:
    merged: list[Slot] = []
    for slot in sorted(slots, key=lambda candidate: candidate.start):
        if merged and slot.start < merged[-1].end:
            merged[-1] = Slot(start=merged[-1].start, end=max(merged[-1].end, slot.end))
        else:
            merged.append(slot)
    return tuple(merged)


def _ceilToStep(moment: datetime) -> datetime:
    STEP_MINUTES = 5
    floored = moment.replace(minute=moment.minute - moment.minute % STEP_MINUTES, second=0, microsecond=0)
    if floored < moment:
        floored += timedelta(minutes=STEP_MINUTES)
    return floored


def subtractSlots(slots: Iterable[Slot], busy: Iterable[Slot]) -> tuple[Slot, ...]:
    busy_sorted = sorted(busy, key=lambda taken: taken.start)
    free = []
    for slot in slots:
        pieces = [slot]
        for taken in busy_sorted:
            pieces = [left for piece in pieces for left in _subtractInterval(piece, taken.start, taken.end)]
        free.extend(pieces)
    return tuple(free)


def _subtractInterval(piece: Slot, busy_start: datetime, busy_end: datetime) -> tuple[Slot, ...]:
    if busy_end <= piece.start or busy_start >= piece.end:
        return (piece,)
    remaining = []
    if busy_start > piece.start:
        remaining.append(Slot(start=piece.start, end=busy_start))
    if busy_end < piece.end:
        remaining.append(Slot(start=busy_end, end=piece.end))
    return tuple(remaining)
