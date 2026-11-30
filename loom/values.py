"""Check the type of one value, and return the value with that type.

Each check raises ValueError when the value has another type or is out of range. The message starts with `name`:

    [web] port must be a positive whole number, got 0
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar


def enforceOptional(value: object, enforce: Callable[[object, str], _T], name: str) -> _T | None:
    return None if value is None else enforce(value, name)


def enforceString(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a string, got {value!r}')
    return value


def enforceBool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f'{name} must be true or false, got {value!r}')
    return value


def enforcePositiveInt(value: object, name: str) -> int:
    # bool is a subclass of int. Reject a bool too
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f'{name} must be a positive whole number, got {value!r}')
    return value


def enforceNonNegativeInt(value: object, name: str) -> int:
    # bool is a subclass of int. Reject a bool too
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f'{name} must be a whole number of 0 or more, got {value!r}')
    return value


def enforceStringList(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f'{name} must be a list of strings')
    return tuple(value)


def enforceTable(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f'{name} must be a table')
    return value


def enforceStringTable(value: object, name: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        raise ValueError(f'{name} must be a table of string values')
    return value


### vocabulary #########################################################################


_T = TypeVar('_T')
