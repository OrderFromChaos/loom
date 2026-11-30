"""Find the days that an anchored cadence falls on, and build a checked cadence.

Three consecutive dates of two cadences:

    MonthlyCadence(day=31)          2027-02-28, 2027-03-31, 2027-04-30
    YearlyCadence(month=2, day=29)  2027-02-28, 2028-02-29, 2029-02-28
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from loom.vocabulary import (
    MONTH_NAMES,
    AnchoredCadence,
    CadenceError,
    MonthlyCadence,
    WeekdayCadence,
    YearlyCadence,
)


def dueOn(cadence: AnchoredCadence, day: date) -> bool:
    match cadence:
        case WeekdayCadence(days=days):
            return day.weekday() in days
        case MonthlyCadence(day=day_of_month):
            return day.day == min(day_of_month, calendar.monthrange(day.year, day.month)[1])
        case YearlyCadence(month=month, day=day_of_month):
            return day.month == month and day.day == min(day_of_month, calendar.monthrange(day.year, month)[1])


def findNextAnchorDay(cadence: AnchoredCadence, today: date) -> date | None:
    """Find the first date after today that the cadence falls on, None for a weekday cadence with no days."""
    # a yearly cadence recurs within 366 days, even from February 29
    for offset in range(1, 367):
        candidate = today + timedelta(days=offset)
        if dueOn(cadence, candidate):
            return candidate

    return None


def buildMonthlyCadence(day_of_month: int) -> MonthlyCadence:
    if not 1 <= day_of_month <= 31:
        raise CadenceError(f'day of the month {day_of_month} is out of range (expected 1 to 31)')

    return MonthlyCadence(day=day_of_month)


def buildYearlyCadence(month: int, day_of_month: int) -> YearlyCadence:
    if not 1 <= month <= len(MONTH_NAMES):
        raise CadenceError(f'month {month} is out of range (expected 1 to 12)')
    # 2000 is a leap year, so February 29 passes
    if not 1 <= day_of_month <= calendar.monthrange(2000, month)[1]:
        raise CadenceError(f'{MONTH_NAMES[month - 1]} {day_of_month} is not a date')

    return YearlyCadence(month=month, day=day_of_month)


def parseDateOfYear(raw_date_of_year: str) -> YearlyCadence:
    # matches:
    # `03-14`
    # rejects:
    # `3-14`
    # `03/14`
    matched = re.fullmatch(r'([0-9]{2})-([0-9]{2})', raw_date_of_year)
    if matched is None:
        raise CadenceError(f'date of the year {raw_date_of_year!r} is malformed (expected "MM-DD", like "03-14")')

    return buildYearlyCadence(int(matched.group(1)), int(matched.group(2)))


def formatDateOfYear(cadence: YearlyCadence) -> str:
    return f'{cadence.month:02d}-{cadence.day:02d}'
