// When the URL has ?focus=, the script restores the open folds alone. The server opens the folds on the path to the
// focused task, and the script doesn't close those folds.

(function () {
  'use strict';

  const area = document.body.dataset.area;
  const focused = new URLSearchParams(window.location.search).has('focus');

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

  persist(
    [...document.querySelectorAll('details.task')],
    `loom-open-${area}`,
    (node) => node.dataset.task,
    (node) => node.dataset.done === '1',
  );
  persist(
    [...document.querySelectorAll('details[data-fold]')],
    `loom-folds-${area}`,
    (node) => node.dataset.fold,
    null,
  );
})();
