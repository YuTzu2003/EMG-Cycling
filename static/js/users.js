(() => {
  const shell = document.querySelector('.user-management');
  if (!shell) return;

  const buttons = [...shell.querySelectorAll('[data-user-select]')];
  const panels = [...shell.querySelectorAll('[data-user-panel]')];
  const placeholder = document.getElementById('user-detail-placeholder');
  const directoryQuery = document.getElementById('user-directory-query');
  const roleFilter = document.getElementById('user-role-filter');
  const noMatch = document.getElementById('user-directory-no-match');
  let selectedUser = '';

  const activityLabels = {
    api_access: 'API 讀取',
    upload: 'API 上傳',
    upload_failed: '上傳失敗',
    token_rotated: '建立／重發金鑰',
    token_revoked: '撤銷金鑰',
  };
  const timeFormat = new Intl.DateTimeFormat('zh-TW', {
    timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });

  const activityRow = event => {
    const row = document.createElement('div');
    row.className = 'user-activity-row';
    const main = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = activityLabels[event.action] || event.action;
    const detail = document.createElement('small');
    detail.textContent = [event.target, event.detail].filter(Boolean).join(' · ') || '—';
    const time = document.createElement('time');
    time.dateTime = event.at;
    const parsed = new Date(event.at);
    time.textContent = Number.isNaN(parsed.valueOf()) ? event.at : timeFormat.format(parsed);
    main.append(title, detail);
    row.append(main, time);
    return row;
  };

  const loadActivity = async panel => {
    const area = panel.querySelector('[data-activity-url]');
    if (!area) return;
    const list = area.querySelector('[data-activity-list]');
    const query = area.querySelector('[data-activity-query]').value.trim();
    area._request?.abort();
    const controller = new AbortController();
    area._request = controller;
    list.textContent = '載入紀錄中…';
    try {
      const url = new URL(area.dataset.activityUrl, window.location.href);
      if (query) url.searchParams.set('q', query);
      const response = await fetch(url, { credentials: 'same-origin', signal: controller.signal });
      if (!response.ok) throw new Error('無法取得紀錄');
      const data = await response.json();
      if (controller.signal.aborted) return;
      list.replaceChildren();
      if (!data.events.length) {
        const empty = document.createElement('p');
        empty.className = 'user-activity-empty';
        empty.textContent = query ? 'Not found · 找不到符合搜尋條件的 API 紀錄。' : '目前沒有 API 使用紀錄。';
        list.append(empty);
      } else {
        data.events.forEach(event => list.append(activityRow(event)));
      }
      area.dataset.loaded = 'true';
    } catch (error) {
      if (error.name !== 'AbortError') list.textContent = '讀取紀錄失敗，請稍後重新搜尋。';
    }
  };

  const selectUser = username => {
    selectedUser = username;
    buttons.forEach(button => {
      const active = button.dataset.userSelect === username;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    panels.forEach(panel => {
      const active = panel.dataset.userPanel === username;
      panel.hidden = !active;
      if (active && panel.querySelector('[data-activity-url]')?.dataset.loaded !== 'true') loadActivity(panel);
    });
    placeholder.hidden = Boolean(username);
  };

  buttons.forEach(button => button.addEventListener('click', () => selectUser(button.dataset.userSelect)));
  const updateDirectory = () => {
    const query = directoryQuery.value.trim().toLocaleLowerCase();
    const visible = buttons.filter(button => {
      const matches = button.dataset.userSearch.toLocaleLowerCase().includes(query) && (!roleFilter.value || button.dataset.userRole === roleFilter.value);
      button.closest('.user-directory-row').hidden = !matches;
      return matches;
    });
    noMatch.hidden = visible.length !== 0 || buttons.length === 0;
    if (!visible.some(button => button.dataset.userSelect === selectedUser)) {
      selectUser(visible[0]?.dataset.userSelect || '');
    }
  };
  directoryQuery.addEventListener('input', updateDirectory);
  roleFilter.addEventListener('change', updateDirectory);

  shell.querySelectorAll('[data-activity-query]').forEach(input => {
    let timer;
    input.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => loadActivity(input.closest('[data-user-panel]')), 280);
    });
  });

  shell.querySelectorAll('.js-copy-key').forEach(button => button.addEventListener('click', async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(button.dataset.key);
      } else {
        const field = document.createElement('textarea');
        field.value = button.dataset.key;
        field.setAttribute('readonly', '');
        field.style.position = 'fixed';
        field.style.opacity = '0';
        document.body.append(field);
        field.select();
        const copied = document.execCommand('copy');
        field.remove();
        if (!copied) throw new Error('copy failed');
      }
      button.textContent = '已複製';
    } catch {
      window.AppAlerts?.notify('無法自動複製，請手動選取金鑰。', 'warning');
    }
  }));

  const initial = shell.dataset.selectedUser;
  selectUser(buttons.find(button => button.dataset.userSelect === initial)?.dataset.userSelect
    || buttons[0]?.dataset.userSelect || '');

  const issued = shell.querySelector('[data-issued-key]');
  if (issued && window.Swal) {
    const content = issued.querySelector('.user-key-field');
    const container = document.createElement('div');
    const notice = document.createElement('p');
    notice.textContent = '完整金鑰僅顯示這一次，請立即複製保存。';
    container.append(notice, content);
    Swal.fire({
      title: 'API 金鑰已建立',
      html: container,
      confirmButtonText: '完成',
      didOpen: () => { issued.hidden = true; },
    });
  }
})();
