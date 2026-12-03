"""Render the tasks page, the parts of the page that load on demand, and the htmx patch of a task change.

`_buildPageTree()` builds the page as a tree of `_Element` values. `renderTaskChanges()` compares the trees before and
after a change, and returns out-of-band (OOB) swaps of htmx for the elements that differ. A tick and an add on the demo
area gave these swaps, and the row is cut short:

    <div hx-swap-oob="delete:#task-t_demoscpt"></div>
    <div hx-swap-oob="afterbegin:#rows-auto-t_demoscpt"><details class="task" id="auto-task-t_newstep1" ...></div>
    <div hx-swap-oob="innerHTML:#sum-fin-g_shipdemo"><span class="fin-count" data-count="2">2 finished</span></div>
    <input type="hidden" id="loom-version" name="version" value="2" hx-swap-oob="true">

A fold is a `<details>` element with a `data-fold` key. folds.json has the open state that the user chose for a fold.
The body of a closed fold is empty, and `renderFoldBody()` renders the body when the user opens the fold.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time
from enum import Enum
from urllib.parse import quote

from loom import config, graph, scheduler, store, triage
from loom.vocabulary import (
    Area,
    ChildIndex,
    FoldKey,
    Goal,
    GoalId,
    Priority,
    Status,
    Task,
    TaskId,
    TaskOrder,
)
from loom.web import page_shell
from loom.web.web_vocabulary import MoveDirection, View


_RECENT_TREES: dict[_TreeKey, _Element] = {}


def readTasksView(area: Area, area_store: store.Store) -> TasksView:
    """
    Raises:
        StoreError: a data file of the area can't be read or parsed.
    """
    # a write between computeVersion() and the loads leaves a version older than the data, so the next change reloads
    # the page
    version = area_store.computeVersion()
    plan = area_store.loadPlan()
    return TasksView(
        area=area,
        tasks=area_store.loadTasks(),
        goals=area_store.loadGoals(),
        order=area_store.loadPreferences().order,
        at_risk=frozenset(plan.at_risk) if plan is not None else frozenset(),
        folds=area_store.loadFolds(),
        version=version,
    )


def readPagePlace(query: Mapping[str, str]) -> PagePlace:
    root = query.get('root')
    focus = query.get('focus')
    return PagePlace(root=TaskId(root) if root else None, focus=TaskId(focus) if focus else None)


def renderTasksPage(view: TasksView, place: PagePlace) -> str:
    return page_shell.renderPage('tasks', view.area, View.TASKS, renderTasksRoot(view, place))


def renderTasksRoot(view: TasksView, place: PagePlace) -> str:
    """Return the part of the page that `renderTaskChanges()` patches."""
    tree = _buildPageTree(view, place)
    _rememberTree(view, place, tree)
    return (
        f'<div class="tasks-root" id="tasks-root" hx-swap="none" hx-include="#loom-version" '
        f'hx-sync="#tasks-root:queue all">{_renderVersion(view.version, oob=False)}{_renderElement(tree)}</div>'
    )


def renderTaskPanel(view: TasksView, place: PagePlace, task_id: TaskId) -> str | None:
    """Return None when the task doesn't exist."""
    task = view.tasks.get(task_id)
    if task is None:
        return None
    return _renderTaskEditPanel(_buildContext(view, place), task) + _renderTaskDatalist(view.tasks)


def renderChildAdder(view: TasksView, place: PagePlace, task_id: TaskId) -> str | None:
    """Return None when the task doesn't exist."""
    if task_id not in view.tasks:
        return None
    return _renderTaskAddForm(_buildContext(view, place), parent=task_id, goal=None)


def renderFoldBody(view: TasksView, place: PagePlace, key: FoldKey) -> str | None:
    """Return None when the page doesn't have the fold."""
    opened = replace(view, folds={**view.folds, key: True})
    body = _findElement(_buildPageTree(opened, place), f'body-{key}')
    return ''.join(_renderPart(part) for part in body.parts) if body is not None else None


def renderTaskChanges(before: TasksView, after: TasksView, place: PagePlace) -> str | None:
    """Return None when the page has to load again, such as after the first task without a goal."""
    changes = _Changes()
    before_tree = _RECENT_TREES.get(_TreeKey.build(before, place)) or _buildPageTree(before, place)
    after_tree = _buildPageTree(after, place)
    _rememberTree(after, place, after_tree)
    if not _diffElement(before_tree, after_tree, changes):
        return None
    return ''.join((*changes.deletes, *changes.inserts, *changes.updates, _renderVersion(after.version, oob=True)))


def foldTargetExists(key: FoldKey, tasks: Mapping[TaskId, Task], goals: Mapping[GoalId, Goal]) -> bool:
    # matches:
    # `t_demoscpt` in `auto-fin-t_demoscpt`
    # `g_shipdemo` in `goal-g_shipdemo`
    RECORD_ID = re.compile(r'\b[tg]_[a-z0-9_]+')
    return all(record_id in tasks or record_id in goals for record_id in RECORD_ID.findall(key))


def _rememberTree(view: TasksView, place: PagePlace, tree: _Element) -> None:
    """Keep the tree of the last page or patch of each view. A diff from that tree matches the page in the browser,
    including the badges that depend on the time of the render.
    """
    global _RECENT_TREES
    TREE_COUNT = 16
    key = _TreeKey.build(view, place)
    _RECENT_TREES.pop(key, None)
    _RECENT_TREES[key] = tree
    while len(_RECENT_TREES) > TREE_COUNT:
        del _RECENT_TREES[next(iter(_RECENT_TREES))]


def _renderVersion(version: str, *, oob: bool) -> str:
    swap = ' hx-swap-oob="true"' if oob else ''
    return f'<input type="hidden" id="loom-version" name="version" value="{page_shell.escapeHtml(version)}"{swap}>'


def _buildPageTree(view: TasksView, place: PagePlace) -> _Element:
    context = _buildContext(view, place)
    if place.root is not None and place.root in view.tasks:
        return _buildSubtreeView(context, view.tasks[place.root])
    return _buildGoalSections(context, view.goals)


def _buildContext(view: TasksView, place: PagePlace) -> _PageContext:
    now = datetime.now(UTC)
    return _PageContext(
        area=view.area,
        tasks=view.tasks,
        children=graph.groupChildrenByParent(view.tasks),
        blocked=graph.collectDependencyBlockedIds(view.tasks),
        blocks_forward=_groupDependentIds(view.tasks),
        stale=triage.collectOverdueTaskIds(view.tasks, now),
        focus=place.focus,
        open_ids=_collectFocusChainIds(view.tasks, place.focus),
        here=_buildPagePath(view.area, place),
        id_prefix='',
        crumb_html={},
        order=view.order,
        at_risk=view.at_risk,
        folds=view.folds,
        now=now,
        today=config.computeLocalDate(now),
    )


def _buildSubtreeView(context: _PageContext, root_task: Task) -> _Element:
    crumbs = [f'<a href="/{context.area}/tasks">all</a>']
    crumbs.extend(
        f'<a href="/{context.area}/tasks?root={ancestor}">'
        f'{page_shell.escapeHtml(page_shell.findTaskTitle(ancestor, context.tasks))}</a>'
        for ancestor in reversed(graph.listAncestorIds(root_task.id, context.tasks))
    )
    crumbs.append(page_shell.escapeHtml(root_task.title))

    section = _buildGroup(
        '<section class="goal">',
        (_buildRowList(context, 'rows-subtree', (root_task,)),),
        '</section>',
    )
    return _buildGroup('<div>', (f'<nav class="crumbs">{" &rsaquo; ".join(crumbs)}</nav>', section), '</div>')


def _buildGoalSections(context: _PageContext, goals: Mapping[GoalId, Goal]) -> _Element:
    starving = {goal.id for goal in graph.listGoalsWithoutOpenTasks(goals, context.tasks)}
    roots = context.children.get(None, ())
    ordered = sorted(goals.values(), key=graph.computeGoalSortKey)
    active = tuple(goal for goal in ordered if goal.completed is None)

    sections: list[str | _Element] = [
        _buildGoalSection(context, goal, roots, starving=goal.id in starving) for goal in active
    ]
    loose = tuple(task for task in roots if task.goal is None or task.goal not in goals)
    if loose:
        sections.append(_buildLooseSection(context, loose))

    section_count = len(sections)
    sections.append(
        f'<section class="goal add-goal"><form method="post" action="/{context.area}/goals/add" '
        f'class="add-form"><input type="hidden" name="return_to" value="{page_shell.escapeHtml(context.here)}">'
        f'<input type="text" name="title" placeholder="new goal" required>'
        f'<button class="button">Add goal</button></form></section>',
    )
    key = FoldKey('goals')
    focused = context.focus is not None and context.focus in context.tasks
    goals_open = _resolveOpen(context, key, default_open=focused or section_count == 0)
    summary = _buildSummary(key, '', f'{section_count} goal{"s" if section_count != 1 else ""}')
    goals_fold = _buildFold(
        key,
        'all-goals',
        f'fold-{key}',
        goals_open,
        (summary, _buildBody(key, 'goals-body', tuple(sections) if goals_open else ())),
    )

    finished = tuple(goal for goal in ordered if goal.completed is not None)
    return _buildGroup(
        '<div>',
        (
            _buildAutoGroup(context, goals, active),
            goals_fold,
            _buildFinishedGoals(context, finished, roots),
            _renderAreaEnd(context),
        ),
        '</div>',
    )


def _buildGoalSection(
    context: _PageContext,
    goal: Goal,
    roots: tuple[Task, ...],
    *,
    starving: bool,
) -> _Element:
    key = FoldKey(f'goal-{goal.id}')
    is_open = _resolveOpen(context, key, default_open=True)
    hint = ' <span class="starving">out of open tasks &mdash; decompose?</span>' if starving else ''
    goal_roots = tuple(task for task in roots if task.goal == goal.id)
    body = _buildRootsBody(context, key, goal_roots, goal=goal.id) if is_open else _buildBody(key, 'goal-body', ())
    parts = (
        _buildSummary(key, 'goal-head', _renderGoalHead(context, goal, hint)),
        _renderGoalEditPanel(context, goal),
        body,
    )
    return _buildFold(key, 'goal', f'fold-{key}', is_open, parts)


def _renderGoalHead(context: _PageContext, goal: Goal, hint: str) -> str:
    goal_path = f'/{context.area}/goals/{goal.id}'
    finish = page_shell.renderPostButton(
        f'{goal_path}/finish',
        'finish',
        button_class='button small',
        return_to=context.here,
        title='mark this goal finished',
    )
    return (
        f'<h2>{page_shell.escapeHtml(goal.title)}{hint}</h2>'
        f'<label class="row-toggle" for="goal-edit-{goal.id}">edit</label>'
        f'{finish}'
        f'<span class="reorder">{_renderMoveButton(context, goal, MoveDirection.UP)}'
        f'{_renderMoveButton(context, goal, MoveDirection.DOWN)}'
        f'</span>'
    )


def _renderMoveButton(context: _PageContext, goal: Goal, direction: MoveDirection) -> str:
    return page_shell.renderPostButton(
        f'/{context.area}/goals/{goal.id}/move',
        _pickMoveArrow(direction),
        button_class='button small ghost',
        return_to=context.here,
        title=f'move {direction.value}',
        hidden_fields=(('direction', direction.value),),
    )


def _pickMoveArrow(direction: MoveDirection) -> str:
    match direction:
        case MoveDirection.UP:
            return '▲'
        case MoveDirection.DOWN:
            return '▼'


def _renderGoalEditPanel(context: _PageContext, goal: Goal) -> str:
    goal_path = f'/{context.area}/goals/{goal.id}'
    return (
        f'<input type="checkbox" id="goal-edit-{goal.id}" class="panel-state goal-edit-state">'
        f'<div class="panel edit-panel">'
        f'<form method="post" action="{goal_path}/edit" class="edit-form">'
        f'<input type="hidden" name="return_to" value="{page_shell.escapeHtml(context.here)}">'
        f'<label>title <input type="text" name="title" required value="{page_shell.escapeHtml(goal.title)}"></label>'
        f'<label>notes <input type="text" name="notes" value="{page_shell.escapeHtml(goal.notes)}"></label>'
        f'<button class="button">save</button></form></div>'
    )


def _buildLooseSection(context: _PageContext, loose: tuple[Task, ...]) -> _Element:
    key = FoldKey('goal-loose')
    is_open = _resolveOpen(context, key, default_open=True)
    body = _buildRootsBody(context, key, loose, goal=None) if is_open else _buildBody(key, 'goal-body', ())
    return _buildFold(key, 'goal', f'fold-{key}', is_open, (_buildSummary(key, 'goal-head', '<h2>No goal</h2>'), body))


def _buildRootsBody(context: _PageContext, key: FoldKey, roots: tuple[Task, ...], *, goal: GoalId | None) -> _Element:
    open_roots = tuple(task for task in roots if graph.stillOpen(task))
    done_roots = tuple(task for task in roots if not graph.stillOpen(task))
    parts = (
        _buildRowList(context, f'rows-{key}', open_roots),
        _renderTaskAddForm(context, parent=None, goal=goal),
        _buildFinishedFold(context, FoldKey(f'fin-{goal or "loose"}'), done_roots),
    )
    return _buildBody(key, 'goal-body', parts)


def _buildFinishedFold(context: _PageContext, key: FoldKey, done: tuple[Task, ...]) -> _Element:
    """`style.css` hides the fold of 0 tasks. A first finished task then goes into a fold that the page has."""
    is_open = _resolveOpen(context, key, default_open=any(task.id in context.open_ids for task in done))
    summary = _buildSummary(key, '', f'<span class="fin-count" data-count="{len(done)}">{len(done)} finished</span>')
    rows = _buildRowList(context, f'body-{key}', done if is_open else ())
    return _buildFold(key, 'finished-tasks', f'fold-{key}', is_open, (summary, rows))


def _buildAutoGroup(context: _PageContext, goals: Mapping[GoalId, Goal], active: tuple[Goal, ...]) -> _Element:
    """Each row is a duplicate of a row of the goal trees, so the element ids and the fold keys of the row have the
    `auto-` prefix. `style.css` hides the group of 0 tasks.
    """
    key = FoldKey('auto')
    auto_tasks = _listTopmostAutoTasks(context, goals, active)
    is_open = _resolveOpen(context, key, default_open=True)
    lit = ' on' if context.order is TaskOrder.SHORTEST else ''
    toggle = page_shell.renderPostButton(
        f'/{context.area}/tasks/order',
        'shortest first',
        button_class=f'order-toggle{lit}',
        return_to=context.here,
        title='list and schedule the quickest tasks first',
        htmx=True,
    )
    summary = _buildSummary(
        key,
        'goal-head',
        f'<h2>Auto</h2>{toggle}<span class="auto-count" data-count="{len(auto_tasks)}"></span>',
    )
    lanes: tuple[_Element, ...] = ()
    if is_open:
        auto_context = replace(context, id_prefix='auto-', crumb_html=_renderAutoCrumbs(context, goals, auto_tasks))
        lanes = tuple(
            _buildRowList(auto_context, f'rows-auto-lane-{number}', lane, list_class='rows auto-lane')
            for number, lane in enumerate(_sortIntoLanes(context, auto_tasks))
        )
    return _buildFold(key, 'goal auto-group', f'fold-{key}', is_open, (summary, _buildBody(key, 'goal-body', lanes)))


def _sortIntoLanes(context: _PageContext, auto_tasks: tuple[Task, ...]) -> tuple[tuple[Task, ...], ...]:
    """Return 4 lanes for each order. A lane without tasks is in the page too, so a task can move into the lane."""
    now = context.now
    match context.order:
        case TaskOrder.DEADLINE:
            return (tuple(sorted(auto_tasks, key=lambda task: graph.notYetDoable(task, now))), (), (), ())
        case TaskOrder.SHORTEST:
            buckets = scheduler.sortIntoBuckets(auto_tasks, context.at_risk, now)
            return (buckets.at_risk, buckets.quickest, buckets.not_yet, buckets.unestimated)


def _renderAutoCrumbs(
    context: _PageContext,
    goals: Mapping[GoalId, Goal],
    auto_tasks: tuple[Task, ...],
) -> dict[TaskId, str]:
    crumb_html = {}
    for task in auto_tasks:
        goal_id = graph.findEffectiveGoal(task, context.tasks)
        path = [goals[goal_id].title] if goal_id is not None and goal_id in goals else []
        path.extend(
            page_shell.findTaskTitle(ancestor, context.tasks)
            for ancestor in reversed(graph.listAncestorIds(task.id, context.tasks))
        )
        if path:
            crumb_html[task.id] = (
                f'<span class="crumb">{" &rsaquo; ".join(page_shell.escapeHtml(part) for part in path)}</span>'
            )
    return crumb_html


def _listTopmostAutoTasks(
    context: _PageContext,
    goals: Mapping[GoalId, Goal],
    active: tuple[Goal, ...],
) -> tuple[Task, ...]:
    rank = {goal.id: position for position, goal in enumerate(active)}
    ordered_roots = sorted(context.children.get(None, ()), key=lambda root: _computeRootRank(root, rank, goals))
    stack = list(reversed(ordered_roots))
    found = []
    seen: set[TaskId] = set()
    while stack:
        task = stack.pop()
        if task.id in seen:
            continue
        seen.add(task.id)
        if task.auto_schedule and graph.stillOpen(task):
            found.append(task)
            continue
        stack.extend(reversed(context.children.get(task.id, ())))

    return tuple(found)


def _computeRootRank(root: Task, rank: Mapping[GoalId, int], goals: Mapping[GoalId, Goal]) -> int:
    if root.goal is not None and root.goal in rank:
        return rank[root.goal]
    if root.goal is None or root.goal not in goals:
        return len(rank)
    return len(rank) + 1


def _buildFinishedGoals(context: _PageContext, finished: tuple[Goal, ...], roots: tuple[Task, ...]) -> str | _Element:
    if not finished:
        return ''

    key = FoldKey('finished-goals')
    is_open = _resolveOpen(context, key, default_open=False)
    parts: list[str | _Element] = []
    for goal in finished if is_open else ():
        finished_on = config.computeLocalDate(goal.completed).isoformat() if goal.completed else ''
        reopen = page_shell.renderPostButton(
            f'/{context.area}/goals/{goal.id}/reopen',
            'reopen',
            button_class='button small',
            return_to=context.here,
        )
        parts.append(
            f'<div class="goal-head"><h2 class="done">{page_shell.escapeHtml(goal.title)}</h2>'
            f'<span class="badge">finished {finished_on}</span>'
            f'{reopen}</div>',
        )
        goal_roots = tuple(task for task in roots if task.goal == goal.id)
        parts.append(_buildRowList(context, f'rows-fgoal-{goal.id}', goal_roots))

    count = len(finished)
    summary = _buildSummary(key, '', f'{count} finished goal{"s" if count != 1 else ""}')
    body = _buildBody(key, 'goals-body', tuple(parts))
    return _buildFold(key, 'goal finished-goals', f'fold-{key}', is_open, (summary, body))


def _renderAreaEnd(context: _PageContext) -> str:
    if config.CONFIG.areas[context.area].finished is None:
        action, label = 'finish', 'finish area'
        hint = f'take {context.area} off the switcher and stop planning it; its data stays, and + reopens it'
    else:
        action, label = 'reopen', 'reopen area'
        hint = f'put {context.area} back on the switcher and plan it again'

    button = page_shell.renderPostButton(
        f'/{context.area}/area/{action}',
        label,
        button_class='button small ghost',
        title=hint,
    )
    return f'<section class="area-end">{button}</section>'


def _buildRowList(
    context: _PageContext,
    element_id: str,
    tasks: tuple[Task, ...],
    *,
    list_class: str = 'rows',
) -> _Element:
    return _Element(
        element_id=element_id,
        open_tag=f'<div class="{list_class}" id="{element_id}">',
        parts=tuple(_buildRow(context, task) for task in tasks),
        close_tag='</div>',
        patch=_Patch.LIST,
    )


def _buildRow(context: _PageContext, task: Task) -> _Element:
    key = FoldKey(f'{context.id_prefix}{task.id}')
    default_open = task.id in context.open_ids or (task.parent is None and graph.stillOpen(task))
    is_open = _resolveOpen(context, key, default_open=default_open)
    summary = _buildSummary(key, '', _renderTaskSummary(context, task, key), empties_on_change=f'panel-{key}')
    body = _buildRowBody(context, task, key) if is_open else _buildBody(key, 'children', ())
    parts = (
        summary,
        f'<div class="panel edit-panel lazy-panel" id="panel-{key}"></div>',
        body,
        f'<div class="panel child-adder lazy-panel" id="adder-{key}"></div>',
    )
    return _buildFold(key, 'task', f'{context.id_prefix}task-{task.id}', is_open, parts)


def _buildRowBody(context: _PageContext, task: Task, key: FoldKey) -> _Element:
    child_group = context.children.get(task.id, ())
    open_children = tuple(child for child in child_group if graph.stillOpen(child))
    done_children = tuple(child for child in child_group if not graph.stillOpen(child))
    notes = f'<p class="notes">{page_shell.escapeHtml(task.notes)}</p>' if task.notes else ''
    parts = (
        _Element(f'notes-{key}', f'<div class="notes-slot" id="notes-{key}">', (notes,), '</div>', _Patch.SLOT),
        _buildRowList(context, f'rows-{key}', open_children),
        _buildFinishedFold(context, FoldKey(f'{context.id_prefix}fin-{task.id}'), done_children),
    )
    return _buildBody(key, 'children', parts)


def _renderTaskSummary(context: _PageContext, task: Task, key: FoldKey) -> str:
    child_group = context.children.get(task.id, ())
    open_count = sum(1 for child in child_group if graph.stillOpen(child))
    caret = f'<span class="twist">{"&#9656;" if child_group or task.notes else ""}</span>'
    sub_count = f'<span class="sub-count">{open_count}</span>' if open_count else ''

    task_path = f'/{context.area}/tasks/{task.id}'
    tick = ''
    if graph.stillOpen(task):
        tick = page_shell.renderPostButton(
            f'{task_path}/tick',
            '✓',
            button_class='tick',
            form_class='tick-form',
            return_to=context.here,
            title='mark done',
            htmx=True,
        )
    elif task.status is Status.DONE:
        tick = page_shell.renderPostButton(
            f'{task_path}/reopen',
            '✓',
            button_class='tick undo',
            form_class='tick-form',
            return_to=context.here,
            title='mark not done',
            htmx=True,
        )

    badges = []
    if task.estimate_minutes is not None and not graph.stillOpen(task):
        badges.append(f'<span class="badge">{task.estimate_minutes}m</span>')
    if task.not_before is not None and graph.stillOpen(task) and task.not_before > context.now:
        badges.append(f'<span class="badge not-before">from {_formatLocalMoment(task.not_before)}</span>')
    if task.deadline is not None:
        due_now = ' due-now' if task.deadline <= context.today else ''
        badges.append(f'<span class="badge deadline{due_now}">due {task.deadline.isoformat()}</span>')
    if task.status is Status.BLOCKED:
        badges.append('<span class="badge waiting">waiting</span>')
    if task.status is Status.IN_PROGRESS:
        badges.append('<span class="badge doing">doing</span>')
    if task.id in context.blocked:
        badges.append('<span class="badge dep-blocked">dep-blocked</span>')
    if task.id in context.stale:
        badges.append('<span class="badge stale-badge">stale</span>')

    title_class = 'title'
    if task.status in (Status.DONE, Status.DROPPED):
        title_class = 'title done'
    if task.id == context.focus:
        title_class += ' focused'

    row_fields = ''
    if graph.stillOpen(task):
        row_fields = f'{_renderEstimateField(context, task)}{_renderAutoToggle(context, task)}'
    here = quote(context.here, safe='')
    tools = (
        f'{row_fields}'
        f'<button type="button" class="row-toggle" data-panel="panel-{key}" '
        f'data-src="{task_path}/panel?here={here}">edit</button>'
        f'<button type="button" class="row-toggle" data-panel="adder-{key}" '
        f'data-src="{task_path}/adder?here={here}" title="add a step under this">+</button>'
    )
    drill = f'<a class="drill" href="/{context.area}/tasks?root={task.id}" title="drill in">&#8618;</a>'
    title = page_shell.escapeHtml(task.title)
    return (
        f'{caret}{tick}<span class="{title_class}">{title}</span>{context.crumb_html.get(task.id, "")}'
        f'{sub_count}{"".join(badges)}'
        f'{_renderDependencyChips(context, task)}{tools}{drill}'
    )


def _renderEstimateField(context: _PageContext, task: Task) -> str:
    action = f'/{context.area}/tasks/{task.id}/estimate'
    value = task.estimate_minutes if task.estimate_minutes is not None else ''
    return (
        f'<form method="post" action="{action}"{page_shell.renderHtmxPost(action)} class="inline-form est-form">'
        f'<input type="hidden" name="return_to" value="{page_shell.escapeHtml(context.here)}">'
        f'<input type="number" name="estimate_minutes" min="1" value="{value}" placeholder="min" '
        f'title="estimated minutes; Enter saves">'
        f'<span>m</span></form>'
    )


def _renderAutoToggle(context: _PageContext, task: Task) -> str:
    state = ' on' if task.auto_schedule else ''
    return page_shell.renderPostButton(
        f'/{context.area}/tasks/{task.id}/auto',
        'auto',
        button_class=f'auto-toggle{state}',
        return_to=context.here,
        title='toggle auto-scheduling',
        htmx=True,
    )


def _renderDependencyChips(context: _PageContext, task: Task) -> str:
    chips: list[str] = []
    for dependency in task.blocked_by:
        remove = page_shell.renderPostButton(
            f'/{context.area}/tasks/{task.id}/deps/remove',
            '×',
            button_class='chip-x',
            return_to=context.here,
            title='remove dependency',
            hidden_fields=(('blocked_by', dependency),),
            htmx=True,
        )
        chips.append(
            f'<span class="chip">&#9940; needs '
            f'<a href="/{context.area}/tasks?focus={dependency}">'
            f'{page_shell.escapeHtml(page_shell.findTaskTitle(dependency, context.tasks))}</a>'
            f'{remove}</span>',
        )
    chips.extend(
        f'<span class="chip">&rarr; blocks <a href="/{context.area}/tasks?focus={downstream}">'
        f'{page_shell.escapeHtml(page_shell.findTaskTitle(downstream, context.tasks))}</a></span>'
        for downstream in context.blocks_forward.get(task.id, ())
    )

    return ''.join(chips)


def _renderTaskEditPanel(context: _PageContext, task: Task) -> str:
    task_path = f'/{context.area}/tasks/{task.id}'
    status_options = page_shell.renderOptions(((status.value, status.value) for status in Status), task.status.value)
    priority_options = page_shell.renderOptions(
        ((priority.value, priority.value) for priority in Priority),
        task.priority.value,
    )
    estimate = task.estimate_minutes if task.estimate_minutes is not None else ''
    deadline = task.deadline.isoformat() if task.deadline is not None else ''
    not_before_day = not_before_time = ''
    if task.not_before is not None:
        local = task.not_before.astimezone(config.CONFIG.timezone)
        not_before_day = local.date().isoformat()
        not_before_time = local.strftime('%H:%M') if local.time() != time(0) else ''
    checked = ' checked' if task.auto_schedule else ''

    delete = ''
    if not context.children.get(task.id):
        delete = page_shell.renderPostButton(
            f'{task_path}/delete',
            'delete',
            button_class='button danger',
            return_to=context.here,
            htmx=True,
        )

    return_to = page_shell.escapeHtml(context.here)
    return (
        f'<form method="post" action="{task_path}/edit"{page_shell.renderHtmxPost(f"{task_path}/edit")} '
        f'class="edit-form">'
        f'<input type="hidden" name="return_to" value="{return_to}">'
        f'<label>title <input type="text" name="title" required value="{page_shell.escapeHtml(task.title)}"></label>'
        f'<label>notes <input type="text" name="notes" value="{page_shell.escapeHtml(task.notes)}"></label>'
        f'<label>minutes <input type="number" name="estimate_minutes" min="1" value="{estimate}"></label>'
        f'<label>deadline <input type="date" name="deadline" value="{deadline}"></label>'
        f'<label>not before <input type="date" name="not_before_day" value="{not_before_day}"> '
        f'<input type="time" name="not_before_time" value="{not_before_time}"></label>'
        f'<label>status <select name="status">{status_options}</select></label>'
        f'<label>priority <select name="priority">{priority_options}</select></label>'
        f'<label>color {_renderCategorySelect(task)}</label>'
        f'<label class="check"><input type="checkbox" name="auto_schedule"{checked}> auto-schedule</label>'
        f'<button class="button">save</button></form>'
        f'<form method="post" action="{task_path}/deps/add"{page_shell.renderHtmxPost(f"{task_path}/deps/add")} '
        f'class="dep-form">'
        f'<input type="hidden" name="return_to" value="{return_to}">'
        f'<input list="all-tasks" name="blocked_by" placeholder="blocked by (pick a task)">'
        f'<button class="button">add dependency</button></form>'
        f'{delete}'
    )


def _renderTaskAddForm(context: _PageContext, parent: TaskId | None, goal: GoalId | None) -> str:
    action = f'/{context.area}/tasks/add'
    parent_field = f'<input type="hidden" name="parent" value="{parent}">' if parent is not None else ''
    goal_field = f'<input type="hidden" name="goal" value="{goal}">' if goal is not None else ''
    return (
        f'<form method="post" action="{action}"{page_shell.renderHtmxPost(action)} class="add-form">'
        f'<input type="hidden" name="return_to" value="{page_shell.escapeHtml(context.here)}">'
        f'{parent_field}{goal_field}'
        f'<input type="text" name="title" placeholder="add a step" required>'
        f'<input type="number" name="estimate_minutes" min="1" placeholder="min" class="minutes">'
        f'<label class="check"><input type="checkbox" name="auto_schedule"> auto</label>'
        f'<button class="button">Add</button></form>'
    )


def _renderCategorySelect(task: Task) -> str:
    """A task category that isn't in `config.CONFIG.palette` is an option too, so the category isn't cleared when the
    user saves the form.
    """
    names = list(config.CONFIG.palette)
    if task.category is not None and task.category not in config.CONFIG.palette:
        names.append(task.category)
    options = page_shell.renderOptions((('', '(auto)'), *((name, name) for name in names)), task.category)
    return f'<select name="color">{options}</select>'


def _renderTaskDatalist(tasks: Mapping[TaskId, Task]) -> str:
    options = ''.join(
        f'<option value="{task.id}" label="{page_shell.escapeHtml(task.title)}"></option>'
        for task in sorted(tasks.values(), key=lambda task: task.title.lower())
    )
    return f'<datalist id="all-tasks">{options}</datalist>'


def _resolveOpen(context: _PageContext, key: FoldKey, *, default_open: bool) -> bool:
    """For a `?focus=` page, `_resolveOpen()` ignores a closed state of folds.json, so the folds on the path to the
    focused task open.
    """
    stored = context.folds.get(key)
    if stored is None or (context.focus is not None and not stored):
        return default_open
    return stored


def _buildFold(
    key: FoldKey,
    details_class: str,
    element_id: str,
    is_open: bool,
    parts: tuple[str | _Element, ...],
) -> _Element:
    state = 'open' if is_open else 'closed'
    return _Element(
        element_id=element_id,
        open_tag=(
            f'<details class="{details_class}" id="{element_id}" data-fold="{key}" data-state="{state}"'
            f'{" open" if is_open else ""}>'
        ),
        parts=parts,
        close_tag='</details>',
        patch=_Patch.FIXED,
    )


def _buildSummary(
    key: FoldKey,
    summary_class: str,
    inner_html: str,
    *,
    empties_on_change: str | None = None,
) -> _Element:
    class_attribute = f' class="{summary_class}"' if summary_class else ''
    return _Element(
        element_id=f'sum-{key}',
        open_tag=f'<summary{class_attribute} id="sum-{key}">',
        parts=(inner_html,),
        close_tag='</summary>',
        patch=_Patch.SLOT,
        empties_on_change=empties_on_change,
    )


def _buildBody(key: FoldKey, body_class: str, parts: tuple[str | _Element, ...]) -> _Element:
    return _Element(f'body-{key}', f'<div class="{body_class}" id="body-{key}">', parts, '</div>', _Patch.FIXED)


def _buildGroup(open_tag: str, parts: tuple[str | _Element, ...], close_tag: str) -> _Element:
    return _Element(element_id=None, open_tag=open_tag, parts=parts, close_tag=close_tag, patch=_Patch.FIXED)


def _renderElement(element: _Element) -> str:
    return f'{element.open_tag}{_renderInner(element)}{element.close_tag}'


def _renderInner(element: _Element) -> str:
    return ''.join(_renderPart(part) for part in element.parts)


def _renderPart(part: str | _Element) -> str:
    return part if isinstance(part, str) else _renderElement(part)


def _findElement(element: _Element, element_id: str) -> _Element | None:
    if element.element_id == element_id:
        return element
    for part in element.parts:
        if isinstance(part, str):
            continue
        found = _findElement(part, element_id)
        if found is not None:
            return found
    return None


def _diffElement(old: _Element, new: _Element, changes: _Changes) -> bool:
    """Add the swaps that turn `old` into `new` to `changes`. Return False when the page has to load again."""
    if old.open_tag != new.open_tag or old.patch is not new.patch:
        return False

    match new.patch:
        case _Patch.SLOT:
            inner = _renderInner(new)
            if _renderInner(old) != inner:
                changes.updates.append(_renderSwap(f'innerHTML:#{new.element_id}', inner))
                if new.empties_on_change is not None:
                    changes.updates.append(_renderSwap(f'innerHTML:#{new.empties_on_change}', ''))
            return True
        case _Patch.FIXED:
            return _diffParts(old.parts, new.parts, changes)
        case _Patch.LIST:
            return _diffRows(old, new, changes)


def _diffParts(
    old_parts: tuple[str | _Element, ...],
    new_parts: tuple[str | _Element, ...],
    changes: _Changes,
) -> bool:
    if len(old_parts) != len(new_parts):
        return False
    for old_part, new_part in zip(old_parts, new_parts, strict=True):
        if isinstance(old_part, str) or isinstance(new_part, str):
            if old_part != new_part:
                return False
        elif not _diffElement(old_part, new_part, changes):
            return False
    return True


def _diffRows(old_list: _Element, new_list: _Element, changes: _Changes) -> bool:
    """Keep the rows of one longest run in the order before the change, and send each other row again. Send a row with a
    changed open tag again too, because the body of a row is in the page only when the open tag has `open`.
    """
    old_rows = {row.element_id: row for row in _listRows(old_list)}
    old_positions = {row_id: position for position, row_id in enumerate(old_rows)}
    new_rows = _listRows(new_list)
    candidates = [
        row for row in new_rows if row.element_id in old_rows and old_rows[row.element_id].open_tag == row.open_tag
    ]
    kept_positions = _findLongestIncreasingRun([old_positions[row.element_id] for row in candidates])
    kept = {candidates[position].element_id for position in kept_positions}

    changes.deletes.extend(_renderSwap(f'delete:#{row_id}', '') for row_id in old_rows if row_id not in kept)
    previous = None
    for row in new_rows:
        if row.element_id in kept:
            if not _diffElement(old_rows[row.element_id], row, changes):
                return False
        else:
            target = f'afterend:#{previous}' if previous is not None else f'afterbegin:#{new_list.element_id}'
            changes.inserts.append(_renderSwap(target, _renderElement(row)))
        previous = row.element_id
    return True


def _listRows(row_list: _Element) -> tuple[_Element, ...]:
    return tuple(part for part in row_list.parts if not isinstance(part, str))


def _findLongestIncreasingRun(numbers: Sequence[int]) -> frozenset[int]:
    """Return the positions in `numbers` of one longest strictly increasing subsequence."""
    tail_values: list[int] = []
    tail_positions: list[int] = []
    previous: list[int | None] = []
    for position, number in enumerate(numbers):
        length = bisect_left(tail_values, number)
        previous.append(tail_positions[length - 1] if length > 0 else None)
        if length == len(tail_values):
            tail_values.append(number)
            tail_positions.append(position)
        else:
            tail_values[length] = number
            tail_positions[length] = position

    run = set()
    cursor = tail_positions[-1] if tail_positions else None
    while cursor is not None:
        run.add(cursor)
        cursor = previous[cursor]
    return frozenset(run)


def _renderSwap(target: str, inner_html: str) -> str:
    # for each strategy but outerHTML, `htmx` swaps in the content of the <div> and drops the <div>
    return f'<div hx-swap-oob="{target}">{inner_html}</div>'


def _groupDependentIds(tasks: Mapping[TaskId, Task]) -> dict[TaskId, tuple[TaskId, ...]]:
    forward: dict[TaskId, list[TaskId]] = {}
    for task in tasks.values():
        for dependency in task.blocked_by:
            forward.setdefault(dependency, []).append(task.id)
    return {task_id: tuple(sorted(downstream)) for task_id, downstream in forward.items()}


def _collectFocusChainIds(tasks: Mapping[TaskId, Task], focus: TaskId | None) -> frozenset[TaskId]:
    if focus is None:
        return frozenset()
    return frozenset((focus, *graph.listAncestorIds(focus, tasks)))


def _buildPagePath(area: Area, place: PagePlace) -> str:
    query = ''
    if place.root is not None:
        query = f'?root={place.root}'
    elif place.focus is not None:
        query = f'?focus={place.focus}'
    return f'/{area}/tasks{query}'


def _formatLocalMoment(moment: datetime) -> str:
    local = moment.astimezone(config.CONFIG.timezone)
    if local.time() == time(0):
        return local.date().isoformat()
    return local.strftime('%Y-%m-%d %H:%M')


### vocabulary #########################################################################


@dataclass(frozen=True)
class TasksView:
    """`TasksView` has the data of the tasks page of one area. `version` comes from `Store.computeVersion()`."""

    area: Area
    tasks: Mapping[TaskId, Task]
    goals: Mapping[GoalId, Goal]
    order: TaskOrder
    at_risk: frozenset[TaskId]
    folds: Mapping[FoldKey, bool]
    version: str


@dataclass(frozen=True)
class PagePlace:
    root: TaskId | None
    focus: TaskId | None


@dataclass(frozen=True)
class _TreeKey:
    area: Area
    version: str
    place: PagePlace
    folds: tuple[tuple[FoldKey, bool], ...]

    @staticmethod
    def build(view: TasksView, place: PagePlace) -> _TreeKey:
        return _TreeKey(area=view.area, version=view.version, place=place, folds=tuple(sorted(view.folds.items())))


class _Patch(Enum):
    FIXED = 'fixed'  # the parts before and after the change have to match. A string part has to be equal
    SLOT = 'slot'  # `_diffElement()` swaps the whole content when the content changes
    LIST = 'list'  # each part is a row with an id. A row can move, appear, or disappear


@dataclass(frozen=True)
class _Element:
    element_id: str | None
    open_tag: str
    parts: tuple[str | _Element, ...]
    close_tag: str
    patch: _Patch
    empties_on_change: str | None = None


@dataclass(frozen=True)
class _Changes:
    """`renderTaskChanges()` writes the deletes before the inserts. `htmx` swaps in the order of the response, and a
    moved row has one element id before and after the move.
    """

    deletes: list[str] = field(default_factory=list)
    inserts: list[str] = field(default_factory=list)
    updates: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _PageContext:
    area: Area
    tasks: Mapping[TaskId, Task]
    children: ChildIndex
    blocked: frozenset[TaskId]
    blocks_forward: Mapping[TaskId, tuple[TaskId, ...]]
    stale: frozenset[TaskId]
    focus: TaskId | None
    open_ids: frozenset[TaskId]
    here: str
    id_prefix: str
    crumb_html: Mapping[TaskId, str]
    order: TaskOrder
    at_risk: frozenset[TaskId]
    folds: Mapping[FoldKey, bool]
    now: datetime
    today: date
