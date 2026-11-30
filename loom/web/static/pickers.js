// By default, the browser puts the cursor in one segment of the date text on a click on a date input.

(function () {
  'use strict';

  document.addEventListener('click', (event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.type !== 'date') return;
    if (typeof input.showPicker !== 'function') return;
    // showPicker() throws for a read-only input and for a call without user activation
    try { input.showPicker(); } catch { /* nothing to do */ }
  });
})();
