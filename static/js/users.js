(() => {
  const rows = [...document.querySelectorAll('.user-directory-row')];
  const panels = [...document.querySelectorAll('[data-user-panel]')];
  const roleFilter = document.getElementById('user-role-filter');
  const rowTemplate = document.getElementById('user-activity-row');
  const nameOf = row => row.querySelector('[data-user-select]').dataset.userSelect;
  let selected = document.querySelector('.user-management').dataset.selectedUser;

  const loadActivity = async panel => {
    const area = panel.querySelector('[data-activity-url]');
    const list = area.querySelector('[data-activity-list]');
    const query = area.querySelector('[data-activity-query]').value.trim();
    // 連續輸入時取消前一次查詢，避免較慢的舊結果蓋掉新結果。
    area.request?.abort();
    const { signal } = area.request = new AbortController();
    list.textContent = '載入紀錄中…';
    try {
      const response = await fetch(`${area.dataset.activityUrl}?${new URLSearchParams({ q: query })}`, { signal });
      if (!response.ok) throw new Error('無法取得紀錄');
      const { events } = await response.json();
      list.replaceChildren(...events.map(event => {
        const row = rowTemplate.content.cloneNode(true);
        row.querySelector('strong').textContent = event.label;
        row.querySelector('small').textContent = event.detail;
        row.querySelector('time').textContent = event.at;
        return row;
      }));
      if (!events.length) {
        list.innerHTML = '<p class="user-activity-empty"></p>';
        list.firstChild.textContent = query ? 'Not found · 找不到符合搜尋條件的 API 紀錄。' : '目前沒有 API 使用紀錄。';
      }
      area.dataset.loaded = 'true';
    } catch (error) {
      if (error.name !== 'AbortError') list.textContent = '讀取紀錄失敗，請稍後重新搜尋。';
    }
  };

  const selectSection = (panel, section) => {
    panel.querySelectorAll('[data-user-section-tab]').forEach(tab => {
      const active = tab.dataset.userSectionTab === section;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
    });
    panel.querySelectorAll('[data-user-section-panel]').forEach(content => {
      content.hidden = content.dataset.userSectionPanel !== section;
    });
    if (section === 'activity') loadActivity(panel);
  };

  const selectUser = username => {
    selected = username;
    rows.forEach(row => {
      const button = row.querySelector('[data-user-select]');
      const active = nameOf(row) === username;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    panels.forEach(panel => {
      panel.hidden = panel.dataset.userPanel !== username;
      if (!panel.hidden) {
        const activeTab = panel.querySelector('[data-user-section-tab].is-active');
        selectSection(panel, activeTab?.dataset.userSectionTab || 'devices');
      }
    });
    document.getElementById('user-detail-placeholder').hidden = Boolean(username);
  };

  rows.forEach(row => row.querySelector('[data-user-select]').addEventListener('click', () => selectUser(nameOf(row))));
  document.querySelectorAll('[data-user-section-tab]').forEach(tab => {
    tab.addEventListener('click', () => selectSection(tab.closest('[data-user-panel]'), tab.dataset.userSectionTab));
  });
  App.filterList({
    input: document.getElementById('user-directory-query'), select: roleFilter, items: rows,
    matches: row => !roleFilter.value || row.dataset.role === roleFilter.value,
    onChange: visible => {
      document.getElementById('user-directory-no-match').hidden = visible.length > 0 || !rows.length;
      if (!visible.some(row => nameOf(row) === selected)) selectUser(visible.length ? nameOf(visible[0]) : '');
    },
  });
  document.querySelectorAll('[data-activity-query]').forEach(input => {
    let timer;
    input.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => loadActivity(input.closest('[data-user-panel]')), 280);
    });
  });

  selectUser(rows.some(row => nameOf(row) === selected) ? selected : rows.length ? nameOf(rows[0]) : '');
})();
