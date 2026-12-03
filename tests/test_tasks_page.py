"""Tests for the htmx patch of `tasks_page.renderTaskChanges()`.

`_applyPatch()` swaps the out-of-band elements of a patch into the page before the change. The swaps run in the order of
the patch, and the result has to equal the page after the change.

Run from the project root:

    $ uv run pytest tests/test_tasks_page.py
"""

from __future__ import annotations

import html
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from html.parser import HTMLParser

from hypothesis import event, given, settings
from hypothesis import strategies as st

from loom.vocabulary import Area, FoldKey, Goal, GoalId, Priority, Status, Task, TaskId, TaskOrder
from loom.web import tasks_page


_AREA = Area('work')
_GOALS = {
    GoalId('g_one'): Goal(
        id=GoalId('g_one'),
        title='Goal one',
        notes='',
        created=datetime(2026, 1, 1, tzinfo=UTC),
        completed=None,
        position=None,
    ),
    GoalId('g_two'): Goal(
        id=GoalId('g_two'),
        title='Goal two',
        notes='',
        created=datetime(2026, 1, 2, tzinfo=UTC),
        completed=None,
        position=None,
    ),
}


@settings(max_examples=500, deadline=None)
@given(st.data())
def testPatchTurnsOldPageIntoNewPage(data: st.DataObject) -> None:
    before = data.draw(_buildViewStrategy())
    after = data.draw(_buildChangeStrategy(before))
    task_ids = sorted(before.tasks)
    place = data.draw(
        st.sampled_from(
            [
                tasks_page.PagePlace(root=None, focus=None),
                tasks_page.PagePlace(root=task_ids[-1], focus=None),
                tasks_page.PagePlace(root=None, focus=task_ids[-1]),
            ],
        ),
    )

    patch = tasks_page.renderTaskChanges(before, after, place)
    event('reload' if patch is None else 'patch')
    if patch is None:
        return
    patched = _applyPatch(_parseTasksRoot(tasks_page.renderTasksRoot(before, place)), patch)
    assert _serialize(patched) == _serialize(_parseTasksRoot(tasks_page.renderTasksRoot(after, place)))


def testTickOfRootTaskMovesRowIntoFinishedFold() -> None:
    task = _buildTask(TaskId('t_root'), parent=None, goal=GoalId('g_one'), status=Status.TODO)
    before = _buildView({task.id: task}, folds={FoldKey('goals'): True})
    after = replace(before, tasks={task.id: replace(task, status=Status.DONE)}, version=uuid.uuid4().hex)

    patch = tasks_page.renderTaskChanges(before, after, tasks_page.PagePlace(root=None, focus=None))

    assert patch is not None
    assert '<div hx-swap-oob="delete:#task-t_root"></div>' in patch
    assert '<div hx-swap-oob="afterbegin:#body-fin-g_one">' not in patch
    assert '<div hx-swap-oob="innerHTML:#sum-fin-g_one">' in patch


def _buildViewStrategy() -> st.SearchStrategy[tasks_page.TasksView]:
    @st.composite
    def buildView(draw: st.DrawFn) -> tasks_page.TasksView:
        count = draw(st.integers(min_value=1, max_value=9))
        tasks: dict[TaskId, Task] = {}
        for number in range(count):
            task_id = TaskId(f't_{number}')
            parent = draw(st.sampled_from([None, *tasks]))
            tasks[task_id] = _buildTask(
                task_id,
                parent=parent,
                goal=draw(st.sampled_from([None, *_GOALS])) if parent is None else None,
                status=draw(st.sampled_from([Status.TODO, Status.DONE, Status.IN_PROGRESS])),
                auto_schedule=draw(st.booleans()),
                estimate_minutes=draw(st.sampled_from([None, 15, 45, 90])),
                blocked_by=tuple(draw(st.lists(st.sampled_from(sorted(tasks)), max_size=2, unique=True)))
                if tasks
                else (),
            )
        page_keys = ['auto', 'goal-g_one', 'goal-loose', 'fin-g_one', 'fin-loose', 'auto-fin-t_0']
        fold_keys = [
            *page_keys,
            *tasks,
            *(f'auto-{task_id}' for task_id in tasks),
            *(f'fin-{task_id}' for task_id in tasks),
        ]
        folds = draw(st.dictionaries(st.sampled_from(fold_keys).map(FoldKey), st.booleans(), max_size=8))
        # the goal sections are in the page only when the goals fold is open
        folds[FoldKey('goals')] = draw(st.sampled_from([True, True, False]))
        return _buildView(
            tasks,
            order=draw(st.sampled_from(list(TaskOrder))),
            at_risk=frozenset(draw(st.lists(st.sampled_from(sorted(tasks)), max_size=2))),
            folds=folds,
        )

    return buildView()


def _buildChangeStrategy(view: tasks_page.TasksView) -> st.SearchStrategy[tasks_page.TasksView]:
    """Draw the view after one change of `view`."""

    @st.composite
    def buildChange(draw: st.DrawFn) -> tasks_page.TasksView:
        after = replace(view, version=uuid.uuid4().hex)
        tasks = dict(view.tasks)
        task = tasks[draw(st.sampled_from(sorted(tasks)))]
        kind = draw(st.sampled_from(['tick', 'reopen', 'auto', 'estimate', 'add', 'delete', 'order', 'risk', 'title']))
        match kind:
            case 'tick':
                tasks[task.id] = replace(task, status=Status.DONE)
            case 'reopen':
                tasks[task.id] = replace(task, status=Status.TODO)
            case 'auto':
                tasks[task.id] = replace(task, auto_schedule=not task.auto_schedule)
            case 'estimate':
                tasks[task.id] = replace(task, estimate_minutes=draw(st.sampled_from([None, 10, 60, 200])))
            case 'add':
                added = _buildTask(TaskId('t_new'), parent=task.id, goal=None, status=Status.TODO, auto_schedule=True)
                tasks[added.id] = added
            case 'delete':
                if not any(other.parent == task.id for other in tasks.values()):
                    del tasks[task.id]
                    tasks = {
                        other_id: replace(other, blocked_by=tuple(dep for dep in other.blocked_by if dep != task.id))
                        for other_id, other in tasks.items()
                    }
            case 'order':
                order = TaskOrder.SHORTEST if view.order is TaskOrder.DEADLINE else TaskOrder.DEADLINE
                return replace(after, order=order)
            case 'risk':
                return replace(after, at_risk=frozenset({task.id}))
            case 'title':
                tasks[task.id] = replace(task, title='Renamed', notes=draw(st.sampled_from(['', 'a note'])))
        return replace(after, tasks=tasks)

    return buildChange()


def _buildView(
    tasks: dict[TaskId, Task],
    *,
    order: TaskOrder = TaskOrder.DEADLINE,
    at_risk: frozenset[TaskId] = frozenset(),
    folds: dict[FoldKey, bool] | None = None,
) -> tasks_page.TasksView:
    return tasks_page.TasksView(
        area=_AREA,
        tasks=tasks,
        goals=_GOALS,
        order=order,
        at_risk=at_risk,
        folds=folds or {},
        # `tasks_page` caches a tree for each version, and the store's version is unique for each content
        version=uuid.uuid4().hex,
    )


def _buildTask(
    task_id: TaskId,
    *,
    parent: TaskId | None,
    goal: GoalId | None,
    status: Status,
    auto_schedule: bool = False,
    estimate_minutes: int | None = None,
    blocked_by: tuple[TaskId, ...] = (),
) -> Task:
    return Task(
        id=task_id,
        title=f'Task {task_id}',
        status=status,
        parent=parent,
        goal=goal,
        blocked_by=blocked_by,
        notes='',
        estimate_minutes=estimate_minutes,
        deadline=None,
        auto_schedule=auto_schedule,
        priority=Priority.MEDIUM,
        created=datetime(2026, 1, 1, tzinfo=UTC),
        completed=None,
    )


def _parseTasksRoot(page_html: str) -> _Node:
    root = _parseFragment(page_html)
    found = _findById(root, 'tasks-root')
    assert found is not None
    return found


def _applyPatch(page: _Node, patch_html: str) -> _Node:
    """Apply each swap in the order of the patch. `htmx` swaps the out-of-band elements of a response in that order."""
    for swap in _parseFragment(patch_html).children:
        assert isinstance(swap, _Node)
        target_spec = swap.attribute('hx-swap-oob')
        if target_spec == 'true':
            swap.attributes = [(name, value) for name, value in swap.attributes if name != 'hx-swap-oob']
            target = _findById(page, swap.attribute('id'))
            assert target is not None
            _replaceNode(page, target, [swap])
            continue
        strategy, _, selector = target_spec.partition(':')
        target = _findById(page, selector.removeprefix('#'))
        assert target is not None, f'{target_spec} has no target'
        match strategy:
            case 'delete':
                _replaceNode(page, target, [])
            case 'afterend':
                parent = _findParent(page, target)
                position = parent.children.index(target) + 1
                parent.children[position:position] = swap.children
            case 'afterbegin':
                target.children[0:0] = swap.children
            case 'innerHTML':
                target.children = list(swap.children)
    return page


def _replaceNode(page: _Node, target: _Node, replacement: list[_Node | str]) -> None:
    parent = _findParent(page, target)
    position = parent.children.index(target)
    parent.children[position : position + 1] = replacement


def _findById(node: _Node, element_id: str) -> _Node | None:
    if node.attribute('id') == element_id:
        return node
    for child in node.children:
        if isinstance(child, _Node):
            found = _findById(child, element_id)
            if found is not None:
                return found
    return None


def _findParent(node: _Node, target: _Node) -> _Node:
    for child in node.children:
        if child is target:
            return node
        if isinstance(child, _Node):
            try:
                return _findParent(child, target)
            except LookupError:
                continue
    raise LookupError(target.tag)


def _parseFragment(fragment_html: str) -> _Node:
    parser = _TreeParser()
    parser.feed(fragment_html)
    parser.close()
    return parser.root


def _serialize(node: _Node | str) -> str:
    if isinstance(node, str):
        return node
    attributes = ''.join(f' {name}="{html.escape(value or "", quote=True)}"' for name, value in node.attributes)
    if node.tag in _VOID_TAGS:
        return f'<{node.tag}{attributes}>'
    return f'<{node.tag}{attributes}>{"".join(_serialize(child) for child in node.children)}</{node.tag}>'


### vocabulary #########################################################################


_VOID_TAGS = frozenset({'input', 'br', 'hr', 'meta', 'link', 'img', 'col', 'area', 'base', 'embed', 'source', 'wbr'})


@dataclass
class _Node:
    tag: str
    attributes: list[tuple[str, str | None]]
    children: list[_Node | str] = field(default_factory=list)

    def attribute(self, name: str) -> str:
        return next((value or '' for key, value in self.attributes if key == name), '')


class _TreeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node('fragment', [])
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        while len(self.stack) > 1:
            if self.stack.pop().tag == tag:
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(html.escape(data, quote=False))
