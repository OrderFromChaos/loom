"""Handle the POST routes that edit the recurring templates and their steps, or correct the clock of a template."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime

from loom import cadence, recurring, scheduler, store
from loom.vocabulary import (
    DAY_NAMES,
    Cadence,
    CadenceError,
    GoalId,
    IntervalCadence,
    Priority,
    RecurringId,
    RecurringStep,
    RecurringTask,
    StepId,
    TemplateNotFoundError,
    WeekdayCadence,
)
from loom.web import request_fields, responses
from loom.web.web_vocabulary import FormError, Request, Response


def handleAddTemplate(request: Request) -> Response:
    """
    Raises:
        FormError: a field is absent or malformed, or the form has zero or several cadences filled in.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    templates = area_store.loadTemplates()

    blank = RecurringTask(
        id=store.generateRecurringId(),
        title='',
        notes='',
        estimate_minutes=None,
        auto_schedule=False,
        priority=Priority.MEDIUM,
        goal=None,
        cadence=IntervalCadence(every_days=1),
        deadline_after_days=None,
        wait_for_completion=False,
        created=datetime.now(UTC),
        last_added=None,
    )
    template = _applyTemplateForm(request.form, blank)
    templates[template.id] = template
    area_store.saveTemplates(templates)
    return responses.buildReturnRedirect(request, area)


def _applyTemplateForm(form: Mapping[str, str], template: RecurringTask) -> RecurringTask:
    """
    Raises:
        FormError: a field is absent or malformed, or the form has zero or several cadences filled in.
    """
    form_cadence = _readFormCadence(form)
    return replace(
        template,
        title=request_fields.readFormText(form, 'title'),
        notes=form.get('notes', '').strip(),
        estimate_minutes=request_fields.readFormOptionalPositiveInt(form, 'estimate_minutes'),
        auto_schedule='auto_schedule' in form,
        priority=request_fields.readFormEnum(form, 'priority', Priority) if 'priority' in form else template.priority,
        goal=_readFormOptionalGoal(form),
        cadence=form_cadence,
        deadline_after_days=request_fields.readFormOptionalWholeNumber(form, 'deadline_after_days'),
        wait_for_completion='wait_for_completion' in form,
    )


def _readFormCadence(form: Mapping[str, str]) -> Cadence:
    """
    Raises:
        FormError: the form has zero or several cadences filled in, a date lacks the month or the day, or a number is
            malformed or out of range.
    """
    days = frozenset(index for index, name in enumerate(DAY_NAMES) if f'day_{name.lower()}' in form)
    every_days = request_fields.readFormOptionalPositiveInt(form, 'every_days')
    day_of_month = request_fields.readFormOptionalPositiveInt(form, 'day_of_month')
    year_month = request_fields.readFormOptionalPositiveInt(form, 'year_month')
    year_day = request_fields.readFormOptionalPositiveInt(form, 'year_day')
    yearly = year_month is not None or year_day is not None
    if sum([bool(days), every_days is not None, day_of_month is not None, yearly]) != 1:
        raise FormError('pick one cadence: weekdays, every N days, a day of the month, or a date of the year')

    if yearly and (year_month is None or year_day is None):
        raise FormError('a date of the year needs both a month and a day')

    try:
        if day_of_month is not None:
            return cadence.buildMonthlyCadence(day_of_month)
        if year_month is not None and year_day is not None:
            return cadence.buildYearlyCadence(year_month, year_day)
    except CadenceError as exc:
        raise FormError(str(exc)) from exc

    return IntervalCadence(every_days=every_days) if every_days is not None else WeekdayCadence(days=days)


def _readFormOptionalGoal(form: Mapping[str, str]) -> GoalId | None:
    raw_goal = form.get('goal', '').strip()
    return GoalId(raw_goal) if raw_goal else None


def handleEditTemplate(request: Request) -> Response:
    return _handleTemplateChange(request, lambda template: _applyTemplateForm(request.form, template))


def _handleTemplateChange(request: Request, change: Callable[[RecurringTask], RecurringTask]) -> Response:
    """
    Raises:
        FormError: the template doesn't exist, or `change` raised FormError.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    templates = area_store.loadTemplates()
    template = request_fields.findRecord(templates, RecurringId(request.match.group('id')), 'recurring template')
    templates[template.id] = change(template)
    area_store.saveTemplates(templates)
    return responses.buildReturnRedirect(request, area)


def handleDeleteTemplate(request: Request) -> Response:
    """The tasks that the template spawned stay in tasks.json.

    Raises:
        FormError: the template doesn't exist.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    templates = area_store.loadTemplates()
    template = request_fields.findRecord(templates, RecurringId(request.match.group('id')), 'recurring template')

    del templates[template.id]
    area_store.saveTemplates(templates)
    steps = area_store.loadSteps()
    if any(step.template == template.id for step in steps.values()):
        area_store.saveSteps({step_id: step for step_id, step in steps.items() if step.template != template.id})
    return responses.buildReturnRedirect(request, area)


def handlePullAhead(request: Request) -> Response:
    """
    Raises:
        FormError: the template doesn't exist, or the template waits for completion and has an open copy.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    template = request_fields.findRecord(
        area_store.loadTemplates(),
        RecurringId(request.match.group('id')),
        'recurring template',
    )
    if template.wait_for_completion and recurring.countOpenCopies(area_store.loadTasks())[template.id]:
        raise FormError(f'{template.title!r} already has an open copy. Finish it, or delay it to now')

    now = datetime.now(UTC)
    recurring.pullAhead(area, template.id, now)
    scheduler.runPlan(area, now)
    return responses.buildReturnRedirect(request, area)


def handleDelayToNow(request: Request) -> Response:
    area = request_fields.readArea(request)
    template_id = RecurringId(request.match.group('id'))
    now = datetime.now(UTC)
    try:
        recurring.delayToNow(area, template_id, now)
    except TemplateNotFoundError as exc:
        raise FormError(f'recurring template {template_id} does not exist') from exc

    scheduler.runPlan(area, now)
    return responses.buildReturnRedirect(request, area)


def handleSetNextDue(request: Request) -> Response:
    """
    Raises:
        FormError: the template doesn't exist, the cadence isn't an `IntervalCadence`, or the date is absent or
            malformed.
    """

    def setNextDue(template: RecurringTask) -> RecurringTask:
        if not isinstance(template.cadence, IntervalCadence):
            raise FormError(f'{template.title!r} falls on calendar dates. Change its cadence to realign it')
        return replace(template, next_due=request_fields.readFormDate(request.form, 'next_due'))

    return _handleTemplateChange(request, setNextDue)


def handleAddStep(request: Request) -> Response:
    """
    Raises:
        FormError: the template doesn't exist, the parent isn't a step of the template, or a field is absent or
            malformed.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    template = request_fields.findRecord(
        area_store.loadTemplates(),
        RecurringId(request.match.group('id')),
        'recurring template',
    )
    steps = area_store.loadSteps()

    raw_parent = request.form.get('parent', '').strip()
    parent = StepId(raw_parent) if raw_parent else None
    if parent is not None and (parent not in steps or steps[parent].template != template.id):
        raise FormError(f'step {parent} is not part of {template.title!r}')

    step = RecurringStep(
        id=store.generateStepId(),
        template=template.id,
        parent=parent,
        title=request_fields.readFormText(request.form, 'title'),
        estimate_minutes=request_fields.readFormOptionalPositiveInt(request.form, 'estimate_minutes'),
        auto_schedule='auto_schedule' in request.form,
        created=datetime.now(UTC),
    )
    steps[step.id] = step
    area_store.saveSteps(steps)
    return responses.buildReturnRedirect(request, area)


def handleEditStep(request: Request) -> Response:
    """The copies spawned before the edit aren't changed.

    Raises:
        FormError: the step doesn't exist, or a field is absent or malformed.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    steps = area_store.loadSteps()
    step = request_fields.findRecord(steps, StepId(request.match.group('id')), 'recurring step')

    steps[step.id] = replace(
        step,
        title=request_fields.readFormText(request.form, 'title'),
        estimate_minutes=request_fields.readFormOptionalPositiveInt(request.form, 'estimate_minutes'),
        auto_schedule='auto_schedule' in request.form,
    )
    area_store.saveSteps(steps)
    return responses.buildReturnRedirect(request, area)


def handleDeleteStep(request: Request) -> Response:
    """
    Raises:
        FormError: the step doesn't exist.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    steps = area_store.loadSteps()
    step = request_fields.findRecord(steps, StepId(request.match.group('id')), 'recurring step')
    doomed = recurring.collectStepSubtreeIds(step.id, steps)
    area_store.saveSteps({step_id: kept for step_id, kept in steps.items() if step_id not in doomed})
    return responses.buildReturnRedirect(request, area)
