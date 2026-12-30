(() => {
  const form = document.getElementById('test-data-upload-form');
  if (!form) return;
  const inputs = [...form.querySelectorAll('input[type="file"]')];
  const summary = form.querySelector('.test-data-upload-summary');
  const error = form.querySelector('.test-data-upload-error');
  const countFiles = () => inputs.reduce((count, input) => count + input.files.length, 0);
  form.addEventListener('change', () => {
    const count = countFiles();
    summary.textContent = count ? `已選擇 ${count} 個檔案` : '尚未選擇檔案';
    error.hidden = true;
  });
  form.addEventListener('submit', event => {
    if (!countFiles()) {
      event.preventDefault();
      error.hidden = false;
      inputs[0].focus();
      return;
    }
    form.setAttribute('aria-busy', 'true');
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    submit.textContent = '上傳中…';
    summary.textContent = '正在上傳所選檔案，請稍候';
  });
  window.addEventListener('pageshow', () => {
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = false;
    submit.textContent = '上傳資料';
    form.removeAttribute('aria-busy');
    const count = countFiles();
    summary.textContent = count ? `已選擇 ${count} 個檔案` : '尚未選擇檔案';
  });
})();
