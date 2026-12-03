// restore.js replaces the initial scroll of calendar.js and the jump to a #fragment.
//
// The inline script in <head> adds the `restoring` class, and the body is hidden while the class is set. restore.js is
// the last deferred script, so the `finally` block removes the class after tree.js and calendar.js have run.

(function () {
  'use strict';

  const KEY = 'loom-scroll';
  const here = window.location.pathname + window.location.search;

  document.addEventListener('submit', (event) => {
    const scroller = document.querySelector('.week-scroll');
    const form = event.target instanceof HTMLFormElement ? event.target : null;
    // htmx posts a form with hx-post without a page load, so restore.js would restore the saved scroll on a later load
    if (form && form.hasAttribute('hx-post')) return;
    sessionStorage.setItem(KEY, JSON.stringify({
      path: here,
      y: window.scrollY,
      week: scroller ? scroller.scrollTop : null,
      addLine: form && form.classList.contains('add-form') ? addLineKey(form) : null,
    }));
  }, true);

  try {
    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch { saved = null; }
    sessionStorage.removeItem(KEY);
    if (!saved || saved.path !== here) return;

    // the add line was open at the save, and the page is taller while the line is open. Reopen the line before the
    // scroll
    const addLine = saved.addLine ? reopenAddLine(saved.addLine) : null;
    window.scrollTo(0, saved.y);
    if (saved.week !== null) {
      const scroller = document.querySelector('.week-scroll');
      if (scroller) scroller.scrollTop = saved.week;
    }
    if (addLine) {
      // an input under visibility: hidden can't take focus. Show the page before the focus() call
      document.documentElement.classList.remove('restoring');
      addLine.focus({ preventScroll: true });
    }
  } finally {
    document.documentElement.classList.remove('restoring');
  }

  // The id of the `.add-state` checkbox of an auto group row has the prefix `auto-`. The two rows of a task in the auto
  // group and in a goal tree differ in the key.
  function addLineKey(form) {
    const toggle = revealingToggle(form);
    if (toggle) return `toggle:${toggle.id}`;

    const fields = [...form.querySelectorAll('input[type=hidden]')]
      .filter((input) => input.name !== 'return_to')
      .map((input) => `${input.name}=${input.value}`);
    return `form:${form.getAttribute('action')}?${fields.join('&')}`;
  }

  function revealingToggle(form) {
    const panel = form.closest('.child-adder');
    if (!panel || !panel.parentElement) return null;
    return panel.parentElement.querySelector(':scope > .add-state');
  }

  function reopenAddLine(key) {
    const form = [...document.querySelectorAll('form.add-form')].find((candidate) => addLineKey(candidate) === key);
    if (!form) return null;

    const toggle = revealingToggle(form);
    if (toggle) toggle.checked = true;
    for (let fold = form.closest('details'); fold; fold = fold.parentElement.closest('details')) fold.open = true;
    return form.querySelector('input[name=title]');
  }
})();
