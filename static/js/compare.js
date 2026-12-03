// Compare page: keep each A/B preview panel in sync with the selected test record.
(function () {
  'use strict';

  function durLabel(raw) {
    if (raw === '' || raw == null) return '—';
    var s = Math.round(Number(raw));
    if (!isFinite(s)) return '—';
    var m = Math.floor(s / 60);
    var r = s % 60;
    return m > 0 ? m + ' 分 ' + r + ' 秒' : r + ' 秒';
  }

  function render(select) {
    var panel = document.getElementById(select.dataset.preview);
    if (!panel) return;
    var opt = select.options[select.selectedIndex];
    if (!opt) return;
    var fields = {
      date: opt.dataset.date || '—',
      status: opt.dataset.status || '—',
      dur: durLabel(opt.dataset.dur),
      source: opt.dataset.source || '—',
      item: opt.dataset.item || '—',
      emg: opt.dataset.emg != null ? opt.dataset.emg : '—'
    };
    Object.keys(fields).forEach(function (key) {
      var cell = panel.querySelector('[data-field="' + key + '"]');
      if (cell) cell.textContent = fields[key];
    });
  }

  document.querySelectorAll('select[data-preview]').forEach(function (select) {
    select.addEventListener('change', function () { render(select); });
  });

  var first = document.getElementById('first');
  var second = document.getElementById('second');
  var feedback = document.getElementById('compare-selection-feedback');
  var submit = document.querySelector('.compare-submit');
  if (first && second && feedback && submit) {
    var syncSelection = function () {
      var duplicate = first.value === second.value;
      submit.disabled = duplicate;
      feedback.hidden = !duplicate;
      first.setAttribute('aria-invalid', String(duplicate));
      second.setAttribute('aria-invalid', String(duplicate));
    };
    first.addEventListener('change', syncSelection);
    second.addEventListener('change', syncSelection);
    syncSelection();
  }
})();
