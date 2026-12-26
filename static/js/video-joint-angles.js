// 影片分析：送出背景作業並等待結果，顯示骨架影片、踩踏摘要與身體穩定度。
document.querySelectorAll('.video-analysis-area').forEach(panel => {
  const url = panel.dataset.analysisUrl;
  const button = panel.querySelector('.video-joint-run');
  const status = panel.querySelector('.video-joint-status');
  const ankleTarget = panel.querySelector('.video-ankle-chart');
  const anklePlaceholder = panel.querySelector('.video-ankle-placeholder');
  const resultPlayer = panel.querySelector('.video-result-player');
  const resultPlaceholder = panel.querySelector('.video-result-placeholder');
  const summaryTarget = panel.querySelector('.video-summary-cards');
  const postureTarget = panel.querySelector('.video-posture-content');
  const posturePlaceholder = panel.querySelector('.video-posture-placeholder');
  const resultNote = panel.querySelector('.video-result-note');
  const progress = panel.querySelector('.video-analysis-progress');
  const progressLabel = panel.querySelector('.video-analysis-stage');
  const jobMessages = {
    queued: '正在排隊，輪到這筆測試時會自動開始。',
    pose: '正在辨識影片中的姿勢…',
    render: '正在產生骨架影片…',
    transcode: '正在轉換影片格式…',
    emg: '正在對齊並計算 EMG…',
    muscle: '正在計算肌群報告…',
    pdf: '正在產生 PDF 報告…',
  };
  const previewValue = name => panel.querySelector(`[data-preview="${name}"]`);
  const color = name => getComputedStyle(panel).getPropertyValue(name).trim();
  const { average, finite, toolbox, BODY_COLORS } = window.EmgCharts;
  const kneeFlexion = angle => angle == null ? null : 180 - angle;
  let ankleChart, analysis;

  // 踝點軌跡圖只建立一次；點選圖表會跳到該時間的影片畫面。
  function ensureAnkleChart() {
    if (ankleChart) return;
    ankleChart = echarts.init(ankleTarget);
    if (window.ResizeObserver) new ResizeObserver(() => ankleChart.resize()).observe(ankleTarget);
    ankleChart.getZr().on('click', event => {
      if (!analysis || !ankleChart.containPixel('grid', [event.offsetX, event.offsetY])) return;
      const time = ankleChart.convertFromPixel({ xAxisIndex: 0 }, event.offsetX);
      if (Number.isFinite(time)) {
        const clipTime = Math.max(analysis.analysis_start_s, Math.min(analysis.analysis_end_s, time));
        resultPlayer.currentTime = clipTime;
        window.VideoSync?.seek(clipTime);
      }
    });
  }

  function emptyNote(text) {
    return Object.assign(document.createElement('p'), { className: 'video-summary-empty', textContent: text });
  }

  function showInfo() {
    panel.querySelector('.video-preview-empty').hidden = true;
    panel.querySelector('.video-preview-details').hidden = false;
    const alignment = analysis.emg_alignment || {};
    previewValue('source').textContent = analysis.side_video;
    previewValue('front').textContent = analysis.front_video || '—';
    previewValue('side').textContent = { R: '右腳', L: '左腳' }[analysis.side] || '—';
    previewValue('alignment').textContent = Number.isFinite(alignment.anchor_s)
      ? `${Number(alignment.anchor_s).toFixed(2)} 秒${alignment.method === 'manual' ? '（手動設定）' : alignment.uncertainty_s ? `（±${alignment.uncertainty_s} 秒）` : ''}` : (alignment.reason || '未對齊');
  }

  function showSkeleton() {
    const url = analysis.skeleton_url;
    resultPlaceholder.hidden = !!url;
    resultPlayer.hidden = !url;
    resultNote.textContent = url ? '' : analysis.skeleton_error
      ? `骨架影片產生失敗：${analysis.skeleton_error}` : '骨架影片未產生，請重新分析影片。';
    if (url && resultPlayer.getAttribute('src') !== url) {
      resultPlayer.src = url;
      resultPlayer.load();
    }
  }

  // 骨架影片只在分析區間內播放。
  function keepPlayerInAnalyzedRange() {
    if (!analysis) return;
    const end = Math.min(analysis.analysis_end_s, Number.isFinite(resultPlayer.duration) ? resultPlayer.duration : Infinity);
    if (resultPlayer.currentTime > end + .02) { resultPlayer.pause(); resultPlayer.currentTime = end; }
  }

  const jobStorageKey = `video-analysis-job:${location.pathname}`;

  function rememberJob(job) {
    try {
      if (job) sessionStorage.setItem(jobStorageKey, JSON.stringify(job));
      else sessionStorage.removeItem(jobStorageKey);
    } catch {  }
  }

  async function jobResponse(url, options) {
    const response = await fetch(url, { cache: 'no-store', ...options });
    if (response.redirected || response.status === 401) throw new Error('登入已過期，請重新登入。');
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload) throw new Error(payload?.error || `無法讀取影片作業（${response.status}）。`);
    return payload;
  }

  // 每 1.5 秒查詢作業進度；作業記在 sessionStorage，重新整理後可接續等待。
  async function waitForJob(job) {
    while (job.state !== 'done' && job.state !== 'error') {
      const percent = Math.max(0, Math.min(100, Number(job.progress) || 0));
      const message = `${jobMessages[job.stage] || jobMessages.queued} 預估 ${percent}%`;
      progress.querySelector('progress').value = percent;
      progressLabel.textContent = message;
      rememberJob(job);
      window.dispatchEvent(new Event('video-job-update'));
      await new Promise(resolve => setTimeout(resolve, 1500));
      job = { ...job, ...await jobResponse(job.status_url) };
    }
    rememberJob(null);
    window.dispatchEvent(new Event('video-job-update'));
    if (job.state === 'error') throw new Error(job.error || '影片分析失敗。');
  }

  async function runJob(submit) {
    button.disabled = true;
    status.textContent = '分析中';
    progress.hidden = false;
    progressLabel.textContent = '正在送出影片作業…';
    try {
      await waitForJob(await submit());
      showResult(await jobResponse(url), true);
      status.textContent = `分析完成，已儲存 ${analysis.cycles.length} 個完整圈。`;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      progress.hidden = true;
      button.disabled = false;
    }
  }

  resultPlayer.addEventListener('timeupdate', keepPlayerInAnalyzedRange);
  resultPlayer.addEventListener('seeked', keepPlayerInAnalyzedRange);
  resultPlayer.addEventListener('loadedmetadata', keepPlayerInAnalyzedRange);
  resultPlayer.addEventListener('error', () => {
    if (analysis?.skeleton_url) resultNote.textContent = '骨架影片無法載入，請重新分析影片。';
  });
  resultPlayer.addEventListener('play', () => {
    if (analysis && resultPlayer.currentTime >= analysis.analysis_end_s - .02)
      resultPlayer.currentTime = analysis.analysis_start_s;
    keepPlayerInAnalyzedRange();
  });

  function summaryCard(label, value, modifier) {
    const card = document.createElement('div');
    card.className = 'video-summary-card';
    if (modifier) card.classList.add(modifier);
    const l = document.createElement('span'); l.className = 'video-summary-label'; l.textContent = label;
    const v = document.createElement('strong'); v.className = 'video-summary-value'; v.textContent = value;
    card.append(l, v);
    return card;
  }

  function renderRideSummary() {
    summaryTarget.replaceChildren();
    const cycles = analysis.cycles || [];
    const rows = analysis.rows || [];
    if (!cycles.length) {
      summaryTarget.append(emptyNote('這段影片沒有找到完整的踩踏週期。'));
      return;
    }
    const kneeAngles = rows.map(r => kneeFlexion(r[2])).filter(v => v != null);
    const minKnee = kneeAngles.length ? Math.min(...kneeAngles) : null;
    const maxKnee = kneeAngles.length ? Math.max(...kneeAngles) : null;
    const totalDur = cycles[cycles.length - 1][1] - cycles[0][0];
    const cadence = totalDur > 0 ? cycles.length / totalDur * 60 : null;
    const hipTravels = cycles.map(([start, end]) => {
      const ys = rows.filter(r => start <= r[0] && r[0] < end).map(r => r[4].hip?.[1]).filter(v => v != null);
      return ys.length < 2 ? null : (Math.max(...ys) - Math.min(...ys)) * analysis.frame_height;
    }).filter(v => v != null);
    const avgHip = average(hipTravels);
    const [hipScore, hipScoreClass] = avgHip == null ? ['—'] : avgHip < 15 ? ['✓ 穩定', 'is-hip-stable']
      : avgHip < 30 ? ['△ 中等', 'is-hip-moderate'] : ['! 較大', 'is-hip-high'];
    summaryTarget.append(
      summaryCard('完成圈數', `${cycles.length} 圈`),
      summaryCard('平均踏頻', cadence == null ? '—' : `${cadence.toFixed(0)} 轉／分鐘`),
      summaryCard('膝彎曲角度範圍',
                  (minKnee == null || maxKnee == null) ? '—' : `${minKnee.toFixed(2)}° ～ ${maxKnee.toFixed(2)}°`),
      summaryCard('髖部穩定度', hipScore, hipScoreClass),
    );
  }

  function renderPostureSummary() {
    postureTarget.replaceChildren();
    const perCycle = (analysis.cycles || []).map(([start, end]) => {
      const angles = analysis.rows.filter(r => start <= r[0] && r[0] < end).map(r => kneeFlexion(r[2])).filter(v => v != null);
      return angles.length ? Math.max(...angles) : null;
    });
    const maxima = perCycle.filter(v => v != null);
    if (!maxima.length) {
      postureTarget.append(emptyNote('這段影片沒有可計算的膝角資料。'));
      return;
    }
    const scaleMax = Math.max(10, Math.ceil(Math.max(...maxima) / 10) * 10);
    const grid = document.createElement('div');
    grid.className = 'video-depth-bars';
    const top = Math.max(...maxima), bottom = Math.min(...maxima);
    perCycle.forEach((angle, i) => {
      const bar = document.createElement('div');
      bar.className = 'video-depth-bar' + (maxima.length > 1 ? (angle === top ? ' is-max' : angle === bottom ? ' is-min' : '') : '');
      bar.innerHTML = `<span class="video-depth-num">${i + (analysis.first_cycle_number || 2)}</span>`
        + `<span class="video-depth-fill" style="height:${angle == null ? 0 : Math.max(0, angle / scaleMax * 100).toFixed(1)}%"></span>`
        + `<span class="video-depth-value">${angle == null ? '—' : `${angle.toFixed(2)}°`}</span>`;
      grid.append(bar);
    });
    postureTarget.append(grid);
    const mean = average(maxima);
    const variability = Math.sqrt(maxima.reduce((s, v) => s + (v - mean) ** 2, 0) / maxima.length);
    const narrative = document.createElement('p');
    narrative.className = 'video-summary-narrative';
    const stability = variability < 3 ? '非常穩定' : variability < 6 ? '穩定' : '不太一致';
    narrative.textContent = `每圈最大膝彎曲角度平均 ${mean.toFixed(2)}°，圈間標準差 ${variability.toFixed(2)}°，表示踩踏深度${stability}。`;
    postureTarget.append(narrative);
  }

  function showResult(result, reanalyzed = false) {
    analysis = result;
    button.textContent = '重新分析';
    showInfo();
    showSkeleton();
    anklePlaceholder.hidden = posturePlaceholder.hidden = true;
    ankleTarget.hidden = postureTarget.hidden = false;
    ensureAnkleChart();
    requestAnimationFrame(() => ankleChart.resize());
    ankleChart.setOption({
      tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '無資料' : Number(value).toFixed(3) },
      legend: { data: ['踝點軌跡', '週期最低點'] },
      grid: { left: 54, right: 24, top: 48, bottom: 68 },
      xAxis: { type: 'value', min: result.analysis_start_s, max: result.analysis_end_s, name: '影片時間（秒）' },
      yAxis: { type: 'value', inverse: true, min: 0, max: 1, name: '踝點垂直位置' },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 12 }],
      series: [
        { name: '踝點軌跡', type: 'line', data: result.ankle_trace,
          showSymbol: false, connectNulls: false, itemStyle: { color: color('--video-trace') },
          lineStyle: { color: color('--video-trace'), width: 2 },
          markLine: { silent: true, symbol: 'none', label: { show: false },
            data: result.cycles.map(([start]) => ({ xAxis: start, lineStyle: { color: color('--video-trace'), opacity: .22 } })) } },
        { name: '週期最低點', type: 'scatter', data: result.cycle_peaks,
          symbolSize: 10, itemStyle: { color: color('--video-marker') } },
      ],
    }, true);
    renderRideSummary(); renderPostureSummary(); renderStability();
    window.VideoSync?.show(result, reanalyzed);
  }

  function lineChart(node, title, xAxis, yName, series, zoom) {
    const chart = echarts.getInstanceByDom(node) || echarts.init(node);
    chart.setOption({
      title: { text: title, left: 'center' }, toolbox: toolbox(chart, title), legend: { top: 42 },
      tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${Number(value).toFixed(1)}%` },
      grid: { left: 70, right: 28, top: 84, bottom: zoom ? 78 : 58, containLabel: true },
      xAxis: { type: 'value', nameLocation: 'middle', nameGap: 32, ...xAxis },
      yAxis: { type: 'value', scale: true, name: yName, nameLocation: 'middle', nameGap: 48 },
      dataZoom: zoom ? [{ type: 'inside', filterMode: 'none' }, { type: 'slider', height: 16, bottom: 12, filterMode: 'none' }] : [],
      series: series.map(([name, data], index) => ({ name, type: 'line', showSymbol: false, data,
        lineStyle: { width: 2, color: BODY_COLORS[index] }, itemStyle: { color: BODY_COLORS[index] } })),
    }, true);
    requestAnimationFrame(() => chart.resize());
  }

  // 側面以軀幹長、正面以肩寬為 100%；舊的分析結果沒有穩定度時不顯示整個區塊。
  function renderStability() {
    const section = panel.querySelector('.video-stability');
    const measured = analysis.stability || {};
    section.hidden = !measured.side && !measured.front;
    if (section.hidden) return;
    section.querySelectorAll('.video-stability-view').forEach(view => {
      const kind = view.dataset.stability, result = measured[kind];
      const message = view.querySelector('.video-summary-empty');
      message.hidden = !!result?.signals;
      message.textContent = result?.error || '沒有正面影片。';
      view.querySelector('.video-stability-result').hidden = !result?.signals;
      if (!result?.signals) return;
      const unit = kind === 'side' ? '% 軀幹長' : '% 肩寬';
      const viewName = kind === 'side' ? '側面' : '正面';
      const axis = `${unit}（${kind === 'side' ? '向前、向上' : '騎乘者右側'}為正）`;
      const timeAxis = { min: 0, max: Math.ceil(analysis.analysis_end_s), name: '影片時間（秒）' };
      const shown = result.signals.filter(signal => result.series[signal.key]);
      lineChart(view.querySelector('[data-chart="cycle"]'), `${viewName}每圈重複的移動`,
        { min: 0, max: 360, interval: 45, name: '踩踏角度（°，0° = 右腳最高點）' }, axis,
        shown.map(signal => [signal.name, signal.cycle.map((value, index) => [index * 10 + 5, finite(value)])]));
      lineChart(view.querySelector('[data-chart="time"]'), `${viewName}身體位置變化`,
        timeAxis, axis, shown.map(signal => [signal.name, result.series[signal.key]]), true);
      const turns = view.querySelector('[data-chart="turns"]');
      if (turns) lineChart(turns, '正面每圈左右晃動範圍', timeAxis, unit,
        shown.map(signal => [signal.name, result.turns[signal.key]]));
      const number = value => value == null ? '—' : Number(value).toFixed(2);
      view.querySelector('tbody').replaceChildren(...result.signals.map(signal => {
        const row = document.createElement('tr');
        [signal.name, signal.unit === 'deg' ? '度' : unit, number(signal.cycle_amp), number(signal.slow_range),
          number(signal.scatter_sd), number(signal.turn_range_median), number(signal.turn_range_cv)]
          .forEach(text => { row.insertCell().textContent = text; });
        return row;
      }));
      const picture = view.querySelector('.video-stability-picture');
      if (picture) {
        picture.hidden = !result.picture;
        if (result.picture) picture.querySelector('img').src = result.picture;
      }
    });
  }
  if (window.ResizeObserver) {
    const resizer = new ResizeObserver(entries => entries.forEach(entry => echarts.getInstanceByDom(entry.target)?.resize()));
    panel.querySelectorAll('.video-stability .qt-chart').forEach(node => resizer.observe(node));
  }

  const submit = fields => jobResponse(url, { method: 'POST',
    body: new URLSearchParams({ csrf: panel.dataset.csrf, ...fields }) });

  // 載入上次分析；骨架影片遺失但資料完整時自動重新產生。
  async function loadSaved({ restore = true } = {}) {
    status.textContent = '正在載入上次分析…';
    try {
      const response = await fetch(url, { cache: 'no-store' });
      if (response.status === 404) { status.textContent = '等待分析'; return; }
      if (!response.ok) throw new Error(`載入上次分析失敗（${response.status}）`);
      showResult(await response.json());
      const when = analysis.saved_at ? new Date(analysis.saved_at * 1000).toLocaleString('zh-TW', { hour12: false }) : '';
      status.textContent = `已載入上次分析${when ? `（${when}）` : ''}`;
      if (restore && analysis.can_restore_skeleton) await runJob(() => submit({ restore: '1' }));
    } catch (error) {
      status.textContent = error.message || '載入上次分析失敗';
    }
  }

  // 點時間軸的穩定度圖，上方兩支影片跳到同一個時間。
  panel.querySelectorAll('[data-chart="time"], [data-chart="turns"]').forEach(node => node.addEventListener('click', event => {
    const chart = echarts.getInstanceByDom(node), box = node.getBoundingClientRect();
    const point = [event.clientX - box.left, event.clientY - box.top];
    if (chart?.containPixel('grid', point)) window.VideoSync?.seek(chart.convertFromPixel({ xAxisIndex: 0 }, point[0]), true);
  }));
  window.addEventListener('video-alignment-saved', () => loadSaved({ restore: false }));
  button.addEventListener('click', () => runJob(() => submit({})));

  (async () => {
    let pending;
    try { pending = JSON.parse(sessionStorage.getItem(jobStorageKey)); } catch {  }
    await loadSaved({ restore: !pending?.status_url });
    if (pending?.status_url) await runJob(async () => {
      try {
        return { ...pending, ...await jobResponse(pending.status_url) };
      } catch (error) {
        rememberJob(null);
        throw error;
      }
    });
  })();
});
