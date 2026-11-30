"""Pick the calendar color of a task."""

from __future__ import annotations

from loom import config
from loom.vocabulary import Area, Category, Color, Task


def pickTaskColor(task: Task, area: Area) -> Color:
    if task.category is not None:
        preset = config.CONFIG.palette.get(task.category)
        if preset is not None:
            return preset
    return pickTitleColor(task.title, area)


def pickTitleColor(title: str, area: Area) -> Color:
    category = _findTitleCategory(title)
    if category is not None:
        preset = config.CONFIG.palette.get(category)
        if preset is not None:
            return preset
    return config.CONFIG.areas[area].color


def _findTitleCategory(title: str) -> Category | None:
    for rule in config.CONFIG.categories:
        if rule.pattern.search(title):
            return rule.category
    return None
