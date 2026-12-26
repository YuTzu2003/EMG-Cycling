// Show jobs started in this browser tab while the user navigates the website.
(() => {
  const prefix = 'video-analysis-job:';
  const labels = { queued: '等待分析', pose: '正在辨識姿勢', render: '正在產生骨架影片',
    transcode: '正在轉換影片格式', emg: '正在計算肌電分析',
    muscle: '正在計算肌群報告', pdf: '正在產生 PDF 報告' };
  const notice = document.createElement('aside');
  notice.className = 'video-job-notice';
  notice.hidden = true;
  notice.setAttribute('aria-live', 'polite');
  document.body.append(notice);

  async function refresh() {
    const keys = Object.keys(sessionStorage).filter(key => key.startsWith(prefix));
    const cards = [];
    for (const key of keys) {
      let saved;
      try { saved = JSON.parse(sessionStorage.getItem(key)); } catch { continue; }
      if (!saved?.status_url) continue;
      try {
        const response = await fetch(saved.status_url, { cache: 'no-store' });
        if (!response.ok || response.redirected) continue;
        const job = await response.json();
        const card = document.createElement('div');
        const heading = document.createElement('strong');
        const detail = document.createElement('span');
        const bar = document.createElement('progress');
        const link = document.createElement('a');
        const percent = Math.max(0, Math.min(100, Number(job.progress) || 0));
        heading.textContent = job.state === 'done' ? '影片分析完成' : job.state === 'error' ? '影片分析未完成' : '影片分析進行中';
        detail.textContent = job.state === 'done' ? '已儲存分析結果' : job.state === 'error'
          ? (job.error || '請返回查看分析狀態') : `${labels[job.stage] || '處理中'} · 預估 ${percent}%`;
        bar.max = 100;
        bar.value = percent;
        link.href = `${key.slice(prefix.length)}?view=combined&angle_section=video`;
        link.textContent = job.state === 'done' ? '查看結果' : '查看影片分析';
        card.append(heading, detail, bar, link);
        if (job.state === 'done' || job.state === 'error') {
          const close = document.createElement('button');
          close.type = 'button';
          close.className = 'btn btn-secondary btn-sm';
          close.textContent = '關閉';
          close.addEventListener('click', () => { sessionStorage.removeItem(key); refresh(); });
          card.append(close);
        }
        cards.push(card);
      } catch { /* A temporary connection failure does not stop the server job. */ }
    }
    notice.replaceChildren(...cards);
    notice.hidden = !cards.length;
  }
  window.addEventListener('video-job-update', refresh);
  refresh();
  setInterval(refresh, 3000);
})();
