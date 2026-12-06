(() => {
  const issued = document.getElementById('account-issued-key');
  const copyForm = document.getElementById('account-copy-form');
  if (copyForm) copyForm.addEventListener('submit', async event => {
    event.preventDefault();
    const button = copyForm.querySelector('button');
    button.disabled = true;
    try {
      const response = await fetch(copyForm.action, { method: 'POST', body: new FormData(copyForm), credentials: 'same-origin', cache: 'no-store' });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || '無法取得金鑰。');
      try {
        if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable');
        await navigator.clipboard.writeText(data.token);
        window.AppAlerts?.notify('已複製完整金鑰。', 'success');
      } catch {
        if (window.Swal) {
          Swal.fire({ title: '複製完整金鑰', input: 'text', inputValue: data.token, inputAttributes: { readonly: 'readonly', 'aria-label': '完整 API 金鑰' }, text: '請選取金鑰後按 Ctrl+C 複製。', confirmButtonText: '完成', didOpen: () => Swal.getInput().select() });
        } else {
          window.prompt('請複製完整金鑰：', data.token);
        }
      }
    } catch (error) {
      window.AppAlerts?.notify(error.message || '無法取得金鑰。', 'danger');
    } finally {
      button.disabled = false;
    }
  });
  if (!issued) return;
  const originalParent = issued.parentElement;
  const copy = issued.querySelector('#copy-account-key');
  const input = issued.querySelector('#issued-account-key');
  const status = issued.querySelector('#account-copy-status');
  const key = input.value;
  copy.addEventListener('click', async () => {
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(key);
        copied = true;
      }
    } catch { /* Try the selectable field if Clipboard API is unavailable. */ }
    if (!copied) {
      input.focus();
      input.select();
      input.setSelectionRange(0, input.value.length);
      try { copied = document.execCommand('copy'); } catch { /* Allow manual copy. */ }
    }
    if (copied) {
      copy.textContent = '已複製';
      status.textContent = '已複製完整金鑰。';
    } else {
      status.textContent = '已選取金鑰，請按 Ctrl+C（Mac 為 Command+C）複製。';
    }
  });
  if (window.Swal) {
    const keyField = issued.querySelector('.user-key-field');
    Swal.fire({
      title: 'API 金鑰已建立', html: issued, confirmButtonText: '完成',
      customClass: { popup: 'account-key-dialog' },
      didOpen: () => Swal.getActions().prepend(copy),
      willClose: () => { keyField.append(copy); originalParent.append(issued); },
    });
  }
})();
