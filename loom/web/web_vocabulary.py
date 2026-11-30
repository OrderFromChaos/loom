"""Define the types of `loom.web`."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from http import HTTPStatus

from loom.vocabulary import Area


class View(Enum):
    CALENDAR = 'calendar'
    TASKS = 'tasks'
    RECURRING = 'recurring'
    DEADLINES = 'deadlines'
    ACHIEVEMENTS = 'achievements'
    SETTINGS = 'settings'


@dataclass(frozen=True)
class BlockBox:
    top_percent: float
    height_percent: float
    column: int  # the box is in this sub-column of the overlap group
    columns: int  # the lane is split into this many sub-columns for the overlap group


class MoveDirection(Enum):
    UP = 'up'
    DOWN = 'down'

    def computeOffset(self) -> int:
        match self:
            case MoveDirection.UP:
                return -1
            case MoveDirection.DOWN:
                return 1


class FormError(RuntimeError):
    """A form or query value is absent or malformed, or the request conflicts with the data."""


@dataclass(frozen=True)
class Request:
    match: re.Match[str]
    query: Mapping[str, str]
    form: Mapping[str, str]
    home_area: Area  # this area is the `--area` of `loom serve`


@dataclass(frozen=True)
class Response:
    status: HTTPStatus
    body: str | bytes
    content_type: str
    location: str | None
    restart: bool = False  # when True, the server re-executes itself after the response is sent


RouteHandler = Callable[[Request], Response]
