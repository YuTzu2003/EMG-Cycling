// 系統狀態頁：定時重新讀取內容；有作業執行時每 3 秒更新，其餘每 15 秒。
(() => {
  const body = document.getElementById('system-status');
  const updated = document.querySelector('.system-updated');
  if (!body) return;

  async function refresh() {
    if (!document.hidden) {
      try {
        const response = await fetch(body.dataset.url, { cache: 'no-store' });
        if (response.redirected) { window.location.reload(); return; }
        if (!response.ok) throw new Error(String(response.status));
        body.innerHTML = await response.text();
        updated.textContent = `更新時間 ${new Date().toLocaleTimeString('zh-TW', { hour12: false })}`;
        updated.classList.remove('is-offline');
      } catch {
        updated.textContent = '網站沒有回應，稍後自動重試';
        updated.classList.add('is-offline');
      }
    }
    schedule();
  }
  function schedule() {
    const active = Number(body.querySelector('.system-jobs')?.dataset.active) > 0;
    setTimeout(refresh, active || document.hidden ? 3000 : 15000);
  }
  schedule();
})();
