"""Compute the boxes of calendar blocks from spans of minutes.

A span outside the window maps to None.
"""

from __future__ import annotations

from collections.abc import Sequence

from loom.web.web_vocabulary import BlockBox


def computeBlockBoxes(
    spans: Sequence[tuple[int, int]],
    day_start_minute: int,
    day_end_minute: int,
) -> tuple[BlockBox | None, ...]:
    window = day_end_minute - day_start_minute
    clipped: list[tuple[int, int] | None] = []
    for start, end in spans:
        visible_start = max(start, day_start_minute)
        visible_end = min(end, day_end_minute)
        clipped.append((visible_start, visible_end) if visible_start < visible_end else None)

    columns = _assignColumns(clipped)

    boxes: list[BlockBox | None] = []
    for span, placed in zip(clipped, columns, strict=True):
        if span is None or placed is None:
            boxes.append(None)
            continue
        start, end = span
        boxes.append(
            BlockBox(
                top_percent=(start - day_start_minute) * 100.0 / window,
                height_percent=(end - start) * 100.0 / window,
                column=placed[0],
                columns=placed[1],
            ),
        )

    return tuple(boxes)


def _assignColumns(spans: Sequence[tuple[int, int] | None]) -> list[tuple[int, int] | None]:
    """Return a (column, column count of the group) pair for each span, or None for a None span.

    A group is a maximal run of spans that overlap transitively, and two spans that touch at an end don't overlap.
    """
    ordered = sorted((span, index) for index, span in enumerate(spans) if span is not None)

    placed: list[tuple[int, int] | None] = [None] * len(spans)
    active: list[tuple[int, int]] = []
    group: list[int] = []
    group_width = 0

    def closeGroup() -> None:
        for member in group:
            column = placed[member]
            if column is not None:
                placed[member] = (column[0], group_width)

    for span, index in ordered:
        start, end = span
        active = [(open_end, column) for open_end, column in active if open_end > start]
        if not active:
            closeGroup()
            group = []
            group_width = 0

        taken = {column for _, column in active}
        column = next(candidate for candidate in range(len(active) + 1) if candidate not in taken)
        active.append((end, column))
        placed[index] = (column, 0)
        group.append(index)
        group_width = max(group_width, column + 1)

    closeGroup()
    return placed
