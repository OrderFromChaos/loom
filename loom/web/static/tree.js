// folds.json on the server has the open state of each fold of the tasks page, and the body of a closed fold of the
// tasks page is empty until the fold opens. localStorage has the open state of each fold of the other pages.
//
// When the URL has ?focus=, the script restores the open folds alone. The server opens the folds on the path to the
// focused task, and the script doesn't close those folds.

(function () {
  'use strict';

  const area = document.body.dataset.area;
  const focused = new URLSearchParams(window.location.search).has('focus');
  const tasksRoot = document.getElementById('tasks-root');

  function persist(nodes, storageKey, keyOf, purge) {
    if (!nodes.length) return;
    let stored = {};
    try { stored = JSON.parse(localStorage.getItem(storageKey) || '{}'); } catch { stored = {}; }

    const present = new Set();
    nodes.forEach((node) => {
      const key = keyOf(node);
      present.add(key);
      // a done or dropped task (data-done="1") opens as the server rendered the task
      if (purge && purge(node)) { delete stored[key]; return; }
      if (key in stored && (stored[key] || !focused)) node.open = stored[key];
    });

    // delete the saved keys of folds that aren't on this page, so localStorage doesn't grow without bound
    Object.keys(stored).forEach((key) => { if (!present.has(key)) delete stored[key]; });
    localStorage.setItem(storageKey, JSON.stringify(stored));

    nodes.forEach((node) => {
      node.addEventListener('toggle', () => {
        stored[keyOf(node)] = node.open;
        localStorage.setItem(storageKey, JSON.stringify(stored));
      });
    });
  }

  // a click inside a summary element toggles the details element. The inert tick box of a template step is inside a
  // summary element, so cancel the click
  document.addEventListener('click', (event) => {
    if (event.target instanceof Element && event.target.closest('.tick.inert')) event.preventDefault();
  });

  // an edit or add panel is inside the <details> of the task. When a panel checkbox is checked, open the <details>, or
  // the panel isn't visible
  document.addEventListener('change', (event) => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || !box.classList.contains('panel-state') || !box.checked) return;
    const holder = box.closest('details');
    if (holder) holder.open = true;
  });

  if (tasksRoot) {
    const here = encodeURIComponent(window.location.pathname + window.location.search);

    // toggle doesn't bubble, so the listener runs in the capture phase
    document.addEventListener('toggle', (event) => {
      const fold = event.target;
      if (!(fold instanceof HTMLDetailsElement) || !fold.dataset.state || !tasksRoot.contains(fold)) return;
      const state = fold.open ? 'open' : 'closed';
      // the browser fires toggle for a fold with the open attribute in the HTML, and folds.json has the state of that
      // fold
      if (state === fold.dataset.state) return;
      fold.dataset.state = state;

      const key = fold.dataset.fold;
      const values = { key, open: fold.open ? '1' : '0' };
      htmx.ajax('POST', `/${area}/folds`, { source: tasksRoot, values, swap: 'none' });
      const body = document.getElementById(`body-${key}`);
      if (!body) return;
      // a patch from the server changes only the rows of open folds, so the rows of a closed fold would go stale
      if (!fold.open) { body.replaceChildren(); return; }
      if (body.hasChildNodes()) return;
      const url = `/${area}/tasks/fold?key=${encodeURIComponent(key)}&here=${here}`;
      htmx.ajax('GET', url, { source: tasksRoot, target: body, swap: 'innerHTML' });
    }, true);

    document.addEventListener('click', (event) => {
      const button = event.target instanceof Element ? event.target.closest('button[data-panel]') : null;
      if (!button) return;
      const panel = document.getElementById(button.dataset.panel);
      if (!panel) return;
      if (panel.hasChildNodes()) { panel.replaceChildren(); return; }

      const row = panel.closest('details');
      if (row && !row.open) row.open = true;
      htmx.ajax('GET', button.dataset.src, { source: tasksRoot, target: panel, swap: 'innerHTML' }).then(() => {
        const title = panel.classList.contains('child-adder') ? panel.querySelector('input[name=title]') : null;
        if (title) title.focus();
      });
    });

    // htmx leaves a form as the user filled the form. Clear an add line for the next step, and close an edit panel
    document.body.addEventListener('htmx:afterRequest', (event) => {
      const form = event.detail.elt;
      if (!(form instanceof HTMLFormElement) || !event.detail.successful) return;
      if (form.classList.contains('add-form')) {
        form.reset();
        const title = form.querySelector('input[name=title]');
        if (title) title.focus();
      }
      const panel = form.closest('.edit-panel.lazy-panel');
      if (panel) panel.replaceChildren();
    });

    // htmx doesn't swap a 4xx or 5xx response. Show the error page of the server. A submit without htmx gets the same
    // page
    document.body.addEventListener('htmx:responseError', (event) => {
      const page = new DOMParser().parseFromString(event.detail.xhr.responseText, 'text/html');
      document.replaceChild(document.importNode(page.documentElement, true), document.documentElement);
    });
  }

  const outsideTasks = (node) => !tasksRoot || !tasksRoot.contains(node);
  persist(
    [...document.querySelectorAll('details.task')].filter(outsideTasks),
    `loom-open-${area}`,
    (node) => node.dataset.task,
    (node) => node.dataset.done === '1',
  );
  persist(
    [...document.querySelectorAll('details[data-fold]')].filter(outsideTasks),
    `loom-folds-${area}`,
    (node) => node.dataset.fold,
    null,
  );
})();
