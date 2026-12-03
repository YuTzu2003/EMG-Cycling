(() => {
  const trigger = document.getElementById('open-upload-dialog');
  const template = document.getElementById('session-upload-template');
  if (!trigger || !template) return;

  document.getElementById('edit-session-modal')?.addEventListener('show.bs.modal', event => {
    const button = event.relatedTarget;
    if (!button) return;
    document.getElementById('edit-session-form').action = button.dataset.editUrl;
    document.getElementById('edit-session-name').textContent = button.dataset.sessionName;
    document.getElementById('edit-test-item').value = button.dataset.testItem;
  });

  const openUpload = () => {
    if (!window.Swal) {
      window.AppAlerts?.notify('匯入視窗無法載入，請重新整理後再試。', 'warning');
      return;
    }
    Swal.fire({
      title: '新增／匯入資料',
      html: template.innerHTML,
      width: 'min(680px, calc(100vw - 24px))',
      showCancelButton: true,
      confirmButtonText: '匯入並開始分析',
      cancelButtonText: '取消',
      buttonsStyling: false,
      customClass: {
        popup: 'session-upload-dialog',
        confirmButton: 'btn btn-dark',
        cancelButton: 'btn btn-secondary',
      },
      focusConfirm: false,
      didOpen: popup => {
        const testField = popup.querySelector('#upload-test-id');
        const patientBlock = popup.querySelector('#upload-new-patient');
        const testItemBlock = popup.querySelector('#upload-new-test-item');
        const patientField = popup.querySelector('#upload-patient-id');
        const note = popup.querySelector('#upload-existing-note');
        const syncTarget = () => {
          const existing = Boolean(testField.value);
          patientBlock.hidden = existing;
          testItemBlock.hidden = existing;
          patientField.required = !existing;
          note.hidden = !existing;
        };
        testField.addEventListener('change', syncTarget);
        syncTarget();
      },
      preConfirm: () => {
        const form = Swal.getPopup().querySelector('#session-upload-form');
        if (!form.reportValidity()) return false;
        const files = [...form.querySelectorAll('input[type="file"]')]
          .flatMap(input => [...input.files]);
        if (!files.length || files.some(file => !file.name.toLowerCase().endsWith('.csv'))) {
          Swal.showValidationMessage('請至少選擇一個 CSV 檔案，且所有檔案都必須是 CSV。');
          return false;
        }
        Swal.getConfirmButton().disabled = true;
        form.requestSubmit();
        return false;
      },
    });
  };

  trigger.addEventListener('click', openUpload);
  if (new URLSearchParams(window.location.search).has('upload')) openUpload();
})();
