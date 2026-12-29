// 肌群報告：重新計算並顯示進度，繪製與正常值比較的圖表。
(() => {
  document.querySelectorAll('.score-cell[data-score]').forEach(cell => {
    const score = Number(cell.dataset.score);
    if (Number.isFinite(score)) cell.style.setProperty('--score', `${Math.min(100, Math.max(0, score))}%`);
  });
  const form = document.querySelector('.muscle-report-form');
  if (form) setUpJob(form);
  const data = document.getElementById('muscle-report-data');
  if (data) drawCharts(JSON.parse(data.textContent));

  function setUpJob(form) {
    const labels = { queued: '等待計算', muscle: '正在計算肌群分數', pdf: '正在產生 PDF' };
    const storageKey = `muscle-report-job:${location.pathname}`;
    const progress = form.querySelector('.muscle-report-progress');
    const error = form.querySelector('.muscle-report-error');
    const controls = form.querySelectorAll('button');

    const request = async (url, options) => {
      const response = await fetch(url, { cache: 'no-store', ...options });
      if (response.redirected || response.status === 401) throw new Error('登入已過期，請重新登入。');
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) throw new Error(payload?.error || `無法讀取分析狀態（${response.status}）。`);
      return payload;
    };
    // 作業記在 sessionStorage，重新整理或切換頁籤後會接續顯示進度。
    const follow = async start => {
      controls.forEach(control => { control.disabled = true; });
      progress.hidden = false;
      error.hidden = true;
      try {
        let job = await start();
        while (job.state !== 'done' && job.state !== 'error') {
          sessionStorage.setItem(storageKey, JSON.stringify(job));
          progress.querySelector('progress').value = job.progress;
          progress.querySelector('span').textContent = `${labels[job.stage] || '處理中'} · ${job.progress}%`;
          await new Promise(resolve => setTimeout(resolve, 1500));
          job = { ...job, ...await request(job.status_url) };
        }
        sessionStorage.removeItem(storageKey);
        if (job.state === 'error') throw new Error(job.error || '無法產生肌群報告。');
        location.reload();
      } catch (reason) {
        sessionStorage.removeItem(storageKey);
        error.textContent = reason.message;
        error.hidden = false;
        progress.hidden = true;
        controls.forEach(control => { control.disabled = false; });
      }
    };
    form.addEventListener('submit', event => {
      event.preventDefault();
      const body = new FormData(form);
      follow(() => request(form.action, { method: 'POST', body }));
    });
    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(storageKey)); } catch { }
    if (saved?.status_url) follow(async () => ({ ...saved, ...await request(saved.status_url) }));
  }

  function drawCharts(report) {
    const { finite, toolbox } = window.EmgCharts;
    const MEASURED = '#009c8d';
    const NORMAL = '#6b7280';
    const ANGLES = Array.from({ length: 36 }, (_, index) => index * 10 + 5);
    const resizer = new ResizeObserver(entries => entries.forEach(entry => echarts.getInstanceByDom(entry.target)?.resize()));
    const create = node => {
      const instance = echarts.init(node);
      resizer.observe(node);
      return instance;
    };
    const percent = value => value == null ? '—' : `${Number(value).toFixed(1)}%`;

    const grid = document.getElementById('muscle-normal-charts');
    report.muscles.forEach(muscle => {
      const profile = report.profiles[muscle.name];
      if (!profile) return;
      const node = document.createElement('div');
      node.className = 'qt-chart angle-polar-card';
      grid.append(node);
      const instance = create(node);
      const label = report.labels[muscle.name] || muscle.name;
      // 首尾相接成封閉曲線；角度以同側腳最高點為 0°。
      const closed = values => [...values.map((value, index) => [finite(value), ANGLES[index]]), [finite(values[0]), ANGLES[0] + 360]];
      const line = (name, values, style) => ({ name, type: 'line', coordinateSystem: 'polar', showSymbol: false,
        lineStyle: { width: 2, ...style }, itemStyle: { color: style.color }, data: closed(values) });
      const series = [line('實測', profile.measured, { color: MEASURED })];
      if (profile.normal) series.push(line('正常', profile.normal, { color: NORMAL, type: 'dashed' }));
      const footOnTop = muscle.side === 'L' ? '左腳最高點' : muscle.side === 'R' ? '右腳最高點' : '最高點';
      instance.setOption({
        title: { text: label, left: 'center', top: 18,
          subtext: muscle.shape_r == null ? '' : `形狀相關 r = ${Number(muscle.shape_r).toFixed(2)}` },
        toolbox: { ...toolbox(instance, `${label} 與正常值比較`), top: 96, right: 10 },
        legend: { top: 72, left: 'center', itemGap: 24 },
        tooltip: { trigger: 'item', formatter: item => `${item.seriesName}<br>${item.value[1] % 360}°：${percent(item.value[0])}` },
        polar: { center: ['50%', '65%'], radius: '46%' },
        angleAxis: { type: 'value', min: 0, max: 360, interval: 45, startAngle: 90, clockwise: true,
          axisLabel: { formatter: value => value === 0 ? `0° ${footOnTop}` : `${value}°` } },
        radiusAxis: { min: 0, max: 105, interval: 50, axisLabel: { formatter: value => value > 100 ? '' : `${value}%` } },
        series,
      });
    });
  }
})();
