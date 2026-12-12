// 全站共用：通知、刪除確認、編輯視窗帶值、複製與清單篩選。頁面用 data-* 屬性宣告，不必各寫一份。
(() => {
  const CATEGORIES = {
    success: { icon: 'success', background: '#f0f7f3', color: '#24543b' },
    danger: { icon: 'error', background: '#fff2f2', color: '#823737' },
    warning: { icon: 'warning', background: '#fff8ea', color: '#725923' },
    info: { icon: 'info', background: '#f3f5f7', color: '#344454' },
  };

  const notify = (message, category = 'info') => Swal.fire({
    toast: true, position: 'top-end', text: String(message),
    showConfirmButton: false, timer: 3500, timerProgressBar: true,
    customClass: { popup: 'app-notification-toast' },
    ...CATEGORIES[category] || CATEGORIES.info,
    didOpen: popup => {
      popup.addEventListener('mouseenter', Swal.stopTimer);
      popup.addEventListener('mouseleave', Swal.resumeTimer);
    },
  });

  // 剪貼簿 API 只在 HTTPS 或 localhost 可用；內網 HTTP 改用選取文字後執行複製。
  const copyText = async text => {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const field = Object.assign(document.createElement('textarea'), { value: text, readOnly: true });
      field.style.cssText = 'position:fixed;opacity:0';
      (document.querySelector('.modal.show') || document.body).append(field);
      field.select();
      const copied = document.execCommand('copy');
      field.remove();
      return copied;
    }
  };

  const normalize = text => (text || '').trim().normalize('NFKC').toLocaleLowerCase();
  // 依 data-search 文字與 select 條件即時顯示或隱藏清單項目，每次篩選後回報剩下的項目。
  const filterList = ({ input, select, items, matches = () => true, onChange }) => {
    const update = () => {
      const query = normalize(input.value);
      const visible = items.filter(item => {
        const shown = normalize(item.dataset.search).includes(query) && matches(item);
        item.hidden = !shown;
        return shown;
      });
      onChange(visible);
    };
    input.addEventListener('input', update);
    select?.addEventListener('change', update);
  };

  window.App = { notify, copyText, filterList };

  // form[data-confirm-message]：送出前先跳出確認視窗。
  const confirmedForms = new WeakSet();
  document.addEventListener('submit', async event => {
    const form = event.target.closest('form[data-confirm-message]');
    if (!form || confirmedForms.has(form)) return;
    event.preventDefault();
    const { confirmMessage, confirmTitle = '確認操作', confirmButton = '確認' } = form.dataset;
    const result = await Swal.fire({
      title: confirmTitle, text: confirmMessage, confirmButtonText: confirmButton, icon: 'warning',
      showCancelButton: true, cancelButtonText: '取消', focusCancel: true,
      confirmButtonColor: '#dc3545', cancelButtonColor: '#6c757d',
    });
    if (!result.isConfirmed) return;
    confirmedForms.add(form);
    form.requestSubmit(event.submitter);
    confirmedForms.delete(form);
  });

  // 按鈕的 data-edit-url 與 data-fields（JSON）帶入共用的編輯視窗。
  document.addEventListener('show.bs.modal', event => {
    const { editUrl, fields } = event.relatedTarget?.dataset || {};
    if (!editUrl) return;
    event.target.querySelector('form').action = editUrl;
    Object.entries(JSON.parse(fields)).forEach(([name, value]) => {
      const target = event.target.querySelector(`[data-field="${name}"]`);
      target['value' in target ? 'value' : 'textContent'] = value;
    });
  });

  // button[data-copy]：複製指定文字。
  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-copy]');
    if (!button) return;
    if (await copyText(button.dataset.copy)) button.textContent = '已複製';
    else notify('無法自動複製，請手動選取金鑰。', 'warning');
  });

  document.addEventListener('DOMContentLoaded', async () => {
    const autoOpen = document.querySelector('.modal[data-auto-open]');
    if (autoOpen) bootstrap.Modal.getOrCreateInstance(autoOpen).show();
    for (const [category, message] of JSON.parse(document.getElementById('app-notifications').textContent)) {
      await notify(message, category);
    }
  });

  // 按「上一頁」回到瀏覽器快取的舊畫面時重新整理，避免看到已刪除或修改前的資料。
  window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload();
  });
})();
