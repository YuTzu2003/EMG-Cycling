// PDF 匯出：攔截「匯出 PDF」連結改開項目選單，並帶入目前頁面的分析設定後下載。
(() => {
  const modalElement = document.getElementById('pdf-export-modal');
  const form = document.getElementById('pdf-export-form');

  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || !new URL(link.href).pathname.endsWith('/report.pdf')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    const params = new URLSearchParams(location.search);
    const fields = document.getElementById('pdf-export-settings');
    fields.replaceChildren();
    for (const [name, value] of params) {
      if (name !== 'ftp_w' && (!name.startsWith('angle_') || name === 'angle_section')) continue;
      fields.append(Object.assign(document.createElement('input'), { type: 'hidden', name, value }));
    }
    bootstrap.Modal.getOrCreateInstance(modalElement).show();
  }, true);

  modalElement.querySelectorAll('[data-report-check]').forEach(button => {
    button.addEventListener('click', () => form.querySelectorAll('[name="section"]').forEach(box => {
      box.checked = button.dataset.reportCheck === 'all';
    }));
  });
  let exporting = false;
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (exporting) return;
    if (!form.querySelector('[name="section"]:checked')) {
      App.notify('請至少選擇一個分析項目。', 'warning');
      return;
    }
    const button = form.querySelector('[type="submit"]');
    const status = document.getElementById('pdf-export-status');
    exporting = true;
    button.disabled = true;
    button.textContent = '正在產生 PDF…';
    status.hidden = false;
    status.classList.remove('text-danger');
    status.textContent = '正在整理圖表與分頁，請稍候。';
    try {
      const response = await fetch(form.action, { method: 'POST', body: new FormData(form) });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.error || 'PDF 下載失敗，請稍後重試。');
      }
      if (!response.headers.get('Content-Type')?.includes('application/pdf')) throw new Error('伺服器未傳回 PDF，請重新整理後重試。');
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const filename = response.headers.get('Content-Disposition')?.match(/filename="?([^";]+)"?/)?.[1] || 'analysis.pdf';
      const link = document.createElement('a');
      link.href = objectUrl; link.download = filename;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 60000);
      status.hidden = true;
      App.notify('PDF 已產生，下載已開始。', 'success');
    } catch (error) {
      status.hidden = true;
      App.notify(error.message, 'danger');
    } finally {
      exporting = false;
      button.disabled = false;
      button.textContent = '下載 PDF';
    }
  });
})();
