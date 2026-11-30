"""Pick the calendar color of a task."""

from __future__ import annotations

from loom.config import CONFIG
from loom.vocabulary import Area, Color, Task


def pickTaskColor(task: Task, area: Area) -> Color:
    if task.color is not None:
        preset = CONFIG.palette.get(task.color)
        if preset is not None:
            return preset
    return pickTitleColor(task.title, area)


def pickTitleColor(title: str, area: Area) -> Color:
    category = _findTitleCategory(title)
    if category is not None:
        preset = CONFIG.palette.get(category)
        if preset is not None:
            return preset
    return CONFIG.areas[area].color


def _findTitleCategory(title: str) -> str | None:
    for rule in CONFIG.categories:
        if rule.pattern.search(title):
            return rule.category
    return None
