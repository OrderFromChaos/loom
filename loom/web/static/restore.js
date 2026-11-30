// Keep the viewport where it was across form-post reloads (the PRG round trip).
// On any form submit the scroll position is stashed; when the follow-up page load
// lands on the same path, it is restored — overriding anchor jumps and the calendar's
// default scroll, which only apply to fresh navigations.
//
// An add line that was just used comes back open and focused, so several steps can be
// typed in a row: each Enter adds one and leaves the cursor ready for the next.
//
// This is the last deferred script, so it also lifts the paint hold set in the page
// head: by now tree.js has reapplied folds and calendar.js its initial scroll, and the
// page first appears in its final state instead of visibly snapping into it.

(function () {
  'use strict';

  const KEY = 'loom-scroll';
  const here = window.location.pathname + window.location.search;

  document.addEventListener('submit', (event) => {
    const scroller = document.querySelector('.week-scroll');
    const form = event.target instanceof HTMLFormElement ? event.target : null;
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

    // reopen before scrolling: the line was open when the page was left, so the layout
    // only matches the saved scroll position once it is open again
    const addLine = saved.addLine ? reopenAddLine(saved.addLine) : null;
    window.scrollTo(0, saved.y);
    if (saved.week !== null) {
      const scroller = document.querySelector('.week-scroll');
      if (scroller) scroller.scrollTop = saved.week;
    }
    if (addLine) {
      // a field inside the held (visibility: hidden) page cannot take focus
      document.documentElement.classList.remove('restoring');
      addLine.focus({ preventScroll: true });
    }
  } finally {
    document.documentElement.classList.remove('restoring');
  }

  // An add line under a row is named by the checkbox that reveals it, whose id is unique
  // even for a row shown twice (the Auto group's copy carries a prefix). Any other add
  // line is named by where it posts and what its hidden fields say (which goal, which
  // parent), which no other form on the page shares.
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

  // Open the named line and every fold around it; returns its title field to focus.
  function reopenAddLine(key) {
    const form = [...document.querySelectorAll('form.add-form')].find((candidate) => addLineKey(candidate) === key);
    if (!form) return null;

    const toggle = revealingToggle(form);
    if (toggle) toggle.checked = true;
    for (let fold = form.closest('details'); fold; fold = fold.parentElement.closest('details')) fold.open = true;
    return form.querySelector('input[name=title]');
  }
})();
