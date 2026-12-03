"""Handle the POST routes that change the tasks or the task order of an area, or re-plan the area."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, time

from loom import config, scheduler, store
from loom.vocabulary import Area, Category, GoalId, Priority, Status, Task, TaskId, TaskOrder
from loom.web import request_fields, responses, tasks_page
from loom.web.web_vocabulary import FormError, Request, Response


def handleAddTask(request: Request) -> Response:
    """
    Raises:
        FormError: the parent doesn't exist, or a field is absent or malformed.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    before = _readViewBeforeChange(request, area, area_store)
    tasks = area_store.loadTasks()

    raw_parent = request.form.get('parent', '')
    parent = TaskId(raw_parent) if raw_parent else None
    if parent is not None and parent not in tasks:
        raise FormError(f'parent {parent} does not exist')
    raw_goal = request.form.get('goal', '')

    now = datetime.now(UTC)
    task = Task(
        id=store.generateTaskId(),
        title=request_fields.readFormText(request.form, 'title'),
        status=Status.TODO,
        parent=parent,
        goal=GoalId(raw_goal) if raw_goal else None,
        blocked_by=(),
        notes='',
        estimate_minutes=request_fields.readFormOptionalPositiveInt(request.form, 'estimate_minutes'),
        deadline=request_fields.readFormOptionalDate(request.form, 'deadline'),
        auto_schedule='auto_schedule' in request.form,
        priority=Priority.MEDIUM,
        created=now,
        completed=None,
    )
    tasks[task.id] = task
    area_store.saveTasks(tasks)
    scheduler.runPlan(area, now)
    return _respondToChange(request, area, before)


def handleToggleOrder(request: Request) -> Response:
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    before = _readViewBeforeChange(request, area, area_store)
    preferences = area_store.loadPreferences()
    area_store.savePreferences(replace(preferences, order=_flipTaskOrder(preferences.order)))
    scheduler.runPlan(area, datetime.now(UTC))
    return _respondToChange(request, area, before)


def _flipTaskOrder(order: TaskOrder) -> TaskOrder:
    match order:
        case TaskOrder.DEADLINE:
            return TaskOrder.SHORTEST
        case TaskOrder.SHORTEST:
            return TaskOrder.DEADLINE


def handleEditTask(request: Request) -> Response:
    return _handleTaskChange(request, lambda task: _applyTaskEditForm(request.form, task))


def _handleTaskChange(request: Request, change: Callable[[Task], Task]) -> Response:
    """
    Raises:
        FormError: the task doesn't exist, or `change` raised FormError.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    before = _readViewBeforeChange(request, area, area_store)
    tasks = area_store.loadTasks()
    task = request_fields.findRecord(tasks, TaskId(request.match.group('id')), 'task')
    tasks[task.id] = change(task)
    area_store.saveTasks(tasks)
    scheduler.runPlan(area, datetime.now(UTC))
    return _respondToChange(request, area, before)


def _readViewBeforeChange(request: Request, area: Area, area_store: store.Store) -> tasks_page.TasksView | None:
    return tasks_page.readTasksView(area, area_store) if request.htmx else None


def _respondToChange(request: Request, area: Area, before: tasks_page.TasksView | None) -> Response:
    """
    Raises:
        StoreError: a data file of the area can't be read or parsed.
    """
    if before is None:
        return responses.buildReturnRedirect(request, area)

    after = tasks_page.readTasksView(area, store.openStore(area))
    place = tasks_page.readPagePlace(request_fields.readPathQuery(request_fields.readReturnTarget(request, area)))
    # a different version means that the page shows data older than `before`, so a patch from `before` would be wrong
    if request.form.get('version') != before.version:
        return responses.buildReload()
    patch = tasks_page.renderTaskChanges(before, after, place)
    return responses.buildReload() if patch is None else responses.buildHtmlResponse(patch)


def _applyTaskEditForm(form: Mapping[str, str], task: Task) -> Task:
    """
    Raises:
        FormError: a field is absent or malformed, or the category isn't a palette preset.
    """
    status = request_fields.readFormEnum(form, 'status', Status)
    completed = task.completed
    if status is Status.DONE and completed is None:
        completed = datetime.now(UTC)
    if status is not Status.DONE:
        completed = None

    return replace(
        task,
        title=request_fields.readFormText(form, 'title'),
        notes=form.get('notes', '').strip(),
        estimate_minutes=request_fields.readFormOptionalPositiveInt(form, 'estimate_minutes'),
        deadline=request_fields.readFormOptionalDate(form, 'deadline'),
        status=status,
        priority=request_fields.readFormEnum(form, 'priority', Priority),
        auto_schedule='auto_schedule' in form,
        completed=completed,
        category=_readFormCategory(form, task),
        not_before=_readFormNotBefore(form),
    )


def _readFormCategory(form: Mapping[str, str], task: Task) -> Category | None:
    raw_category = form.get('color', '').strip()
    if not raw_category:
        return None
    if raw_category not in config.CONFIG.palette and raw_category != task.category:
        raise FormError(f'{raw_category!r} is not a palette preset (add it on the Settings page)')
    return Category(raw_category)


def _readFormNotBefore(form: Mapping[str, str]) -> datetime | None:
    """
    Raises:
        FormError: the day or the time is malformed.
    """
    day = request_fields.readFormOptionalDate(form, 'not_before_day')
    if day is None:
        return None
    time_of_day = (
        request_fields.readFormClock(form, 'not_before_time') if form.get('not_before_time', '').strip() else time(0)
    )
    return datetime.combine(day, time_of_day, tzinfo=config.CONFIG.timezone).astimezone(UTC)


def handleTickTask(request: Request) -> Response:
    return _handleTaskChange(request, lambda task: replace(task, status=Status.DONE, completed=datetime.now(UTC)))


def handleReopenTask(request: Request) -> Response:
    return _handleTaskChange(request, lambda task: replace(task, status=Status.TODO, completed=None))


def handleToggleAuto(request: Request) -> Response:
    return _handleTaskChange(request, lambda task: replace(task, auto_schedule=not task.auto_schedule))


def handleSetEstimate(request: Request) -> Response:
    """
    Raises:
        FormError: the task doesn't exist, or the minutes aren't a positive whole number.
    """

    def setEstimate(task: Task) -> Task:
        return replace(
            task,
            estimate_minutes=request_fields.readFormOptionalPositiveInt(request.form, 'estimate_minutes'),
        )

    return _handleTaskChange(request, setEstimate)


def handleDeleteTask(request: Request) -> Response:
    """
    Raises:
        FormError: the task doesn't exist, or the task has children.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    before = _readViewBeforeChange(request, area, area_store)
    tasks = area_store.loadTasks()
    task = request_fields.findRecord(tasks, TaskId(request.match.group('id')), 'task')

    if any(other.parent == task.id for other in tasks.values()):
        raise FormError(f'{task.title!r} still has children. Delete or move them first')

    del tasks[task.id]
    for other in list(tasks.values()):
        if task.id in other.blocked_by:
            tasks[other.id] = replace(
                other,
                blocked_by=tuple(dependency for dependency in other.blocked_by if dependency != task.id),
            )
    area_store.saveTasks(tasks)
    scheduler.runPlan(area, datetime.now(UTC))
    return _respondToChange(request, area, before)


def handleAddDependency(request: Request) -> Response:
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    before = _readViewBeforeChange(request, area, area_store)
    tasks = area_store.loadTasks()
    task = request_fields.findRecord(tasks, TaskId(request.match.group('id')), 'task')

    dependency = TaskId(request_fields.readFormText(request.form, 'blocked_by'))
    if dependency not in tasks:
        raise FormError(f'{dependency} does not exist (pick a task from the list)')
    if dependency == task.id:
        raise FormError('a task cannot block itself')

    if dependency not in task.blocked_by:
        tasks[task.id] = replace(task, blocked_by=(*task.blocked_by, dependency))
        area_store.saveTasks(tasks)
        scheduler.runPlan(area, datetime.now(UTC))
    return _respondToChange(request, area, before)


def handleRemoveDependency(request: Request) -> Response:
    def removeDependency(task: Task) -> Task:
        dependency = request_fields.readFormText(request.form, 'blocked_by')
        return replace(task, blocked_by=tuple(kept for kept in task.blocked_by if kept != dependency))

    return _handleTaskChange(request, removeDependency)


def handleReschedule(request: Request) -> Response:
    area = request_fields.readArea(request)
    scheduler.runPlan(area, datetime.now(UTC))
    return responses.buildReturnRedirect(request, area)


def handleSaveFold(request: Request) -> Response:
    """Save the open state of one fold of the tasks page, and drop the state of each fold whose task or goal doesn't
    exist.

    Raises:
        FormError: the key is absent or malformed.
    """
    area = request_fields.readArea(request)
    area_store = store.openStore(area)
    folds = area_store.loadFolds()
    folds[request_fields.readFoldKey(request.form)] = request.form.get('open') == '1'
    tasks = area_store.loadTasks()
    goals = area_store.loadGoals()
    area_store.saveFolds({key: state for key, state in folds.items() if tasks_page.foldTargetExists(key, tasks, goals)})
    return responses.buildNoContent()
