(() => {
  const stages = { pose: '姿勢辨識', render: '骨架影片', transcode: '影片轉檔', emg: '肌電分析', muscle: '肌群報告', pdf: 'PDF 報告' };
  const active = new WeakMap();
  function render(node, job) {
    if (!node) return;
    const busy = ['queued', 'running'].includes(job.state);
    const state = job.state === 'running' ? 'running' : job.state === 'queued' ? 'queued' : job.state === 'done' ? 'done' : 'error';
    const percent = Math.max(0, Math.min(100, Number(job.progress) || 0));
    const label = state === 'queued' ? `待處理 · ${percent}%`
      : state === 'running' ? `正在處理中 · ${stages[job.stage] || '分析中'} · ${percent}%`
      : state === 'done' ? '分析完成 · 100%' : `分析錯誤：${job.error || '請重新送出分析'}`;
    node.classList.add('analysis-job-state');
    if (node.classList.contains('session-analysis-badge')) {
      node.classList.remove('is-pending', 'is-processing', 'is-queued', 'is-running', 'is-done', 'is-error');
      node.classList.add(`is-${state}`);
    }
    node.dataset.jobState = state;
    if (node.tagName !== 'BUTTON') node.setAttribute('role', 'status');
    node.replaceChildren();
    if (busy) {
      const spinner = document.createElement('span');
      spinner.className = 'spinner-border spinner-border-sm';
      spinner.setAttribute('aria-hidden', 'true');
      node.append(spinner);
    }
    node.append(document.createTextNode(label));
  }
  async function follow(button, initial, feedback) {
    const target = button || feedback;
    if (!target) return;
    const ticket = {};
    active.set(target, ticket);
    const badge = button?.closest('.session-list-card')?.querySelector('.session-analysis-badge');
    let job = initial;
    while (active.get(target) === ticket) {
      const card = button?.closest('.session-list-card');
      if (card) card.dataset.analysisState = job.state;
      render(badge, job);
      render(feedback, job);
      const busy = ['queued', 'running'].includes(job.state);
      if (button) {
        button.disabled = busy;
        if (busy) render(button, job);
        else {
          button.classList.remove('analysis-job-state');
          delete button.dataset.jobState;
          button.textContent = job.state === 'done' ? '重新分析' : '開始影片分析';
        }
      }
      if (!busy) break;
      await new Promise(resolve => setTimeout(resolve, 2000));
      if (active.get(target) !== ticket) break;
      try {
        const response = await fetch(initial.status_url, { cache: 'no-store' });
        if (response.redirected || response.status === 401) throw new Error('登入已過期，請重新登入');
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || '無法查詢進度');
        job = result;
      } catch (error) {
        // 查詢失敗不表示 worker 分析失敗，也不解除重複送出限制。
        for (const node of [badge, feedback]) if (node) node.textContent = `進度查詢中斷：${error.message}，正在重試`;
      }
    }
  }
  window.AnalysisJobUI = { render, follow };
  document.querySelectorAll('[data-analysis-job]').forEach(card => {
    try {
      const job = JSON.parse(card.dataset.analysisJob);
      if (job?.status_url) follow(card.querySelector('.session-start-analysis'), job);
    } catch { /* 沒有待處理作業時不查詢。 */ }
  });
})();
