// 影片姿勢分析：框選病人、送出背景作業並等待結果、顯示骨架影片與踩踏摘要，以及 EMG 對齊微調。
document.querySelectorAll('.video-analysis-area').forEach(panel => {
  const source = panel.querySelector('.video-joint-source');
  const button = panel.querySelector('.video-joint-run');
  const selectButton = panel.querySelector('.video-patient-select');
  const status = panel.querySelector('.video-joint-status');
  const ankleTarget = panel.querySelector('.video-ankle-chart');
  const anklePlaceholder = panel.querySelector('.video-ankle-placeholder');
  const player = panel.querySelector('.video-joint-player');
  const resultPlayer = panel.querySelector('.video-result-player');
  const resultPlaceholder = panel.querySelector('.video-result-placeholder');
  const overlay = panel.querySelector('.video-joint-overlay');
  const summaryTarget = panel.querySelector('.video-summary-cards');
  const postureTarget = panel.querySelector('.video-posture-content');
  const posturePlaceholder = panel.querySelector('.video-posture-placeholder');
  const resultNote = panel.querySelector('.video-result-note');
  const modalStatus = panel.querySelector('.video-modal-status');
  const progress = panel.querySelector('.video-analysis-progress');
  const progressLabel = panel.querySelector('.video-analysis-stage');
  const jobMessages = {
    queued: '正在排隊，輪到這筆測試時會自動開始。',
    pose: '正在辨識影片中的姿勢…',
    render: '正在產生骨架影片…',
    transcode: '正在轉換影片格式…',
    emg: '正在對齊並計算 EMG…',
  };
  const previewEmpty = panel.querySelector('.video-preview-empty');
  const previewDetails = panel.querySelector('.video-preview-details');
  const previewValue = name => panel.querySelector(`[data-preview="${name}"]`);
  const color = name => getComputedStyle(panel).getPropertyValue(name).trim();
  const { average } = window.EmgCharts;
  const kneeFlexion = angle => angle == null ? null : 180 - angle;
  let ankleChart, analysis, roi, dragStart, draft, requestId = 0;
  let sourceLoaded = null, resultLoaded = null;

  // 踝點軌跡圖只建立一次；點選圖表會跳到該時間的影片畫面。
  function ensureAnkleChart() {
    if (ankleChart) return;
    ankleChart = echarts.init(ankleTarget);
    if (window.ResizeObserver) new ResizeObserver(() => ankleChart.resize()).observe(ankleTarget);
    ankleChart.getZr().on('click', event => {
      if (!analysis || !ankleChart.containPixel('grid', [event.offsetX, event.offsetY])) return;
      const time = ankleChart.convertFromPixel({ xAxisIndex: 0 }, [event.offsetX, event.offsetY])[0];
      if (Number.isFinite(time)) {
        const clipTime = Math.max(analysis.analysis_start_s, Math.min(analysis.analysis_end_s, time));
        resultPlayer.currentTime = clipTime;
      }
    });
  }
  function showPlaceholders(visible) {
    anklePlaceholder.hidden = posturePlaceholder.hidden = !visible;
    ankleTarget.hidden = postureTarget.hidden = visible;
  }
  function emptyNote(text) {
    return Object.assign(document.createElement('p'), { className: 'video-summary-empty', textContent: text });
  }

  function clearAnalysis() {
    requestId += 1;
    analysis = null;
    resultPlayer.pause();
    resultPlayer.removeAttribute('src');
    resultPlayer.load();
    resultLoaded = null;
    summaryTarget.replaceChildren(emptyNote('完成影片分析後顯示騎乘數據。'));
    postureTarget.replaceChildren();
    showPlaceholders(true);
    updatePreview();
    updateViewButtons();
  }

  function updatePreview() {
    previewEmpty.hidden = !!analysis;
    previewDetails.hidden = !analysis;
    if (!analysis) return;
    const side = analysis.side === 'R' ? '右腳' : analysis.side === 'L' ? '左腳' : '—';
    const alignment = analysis.emg_alignment || {};
    previewValue('source').textContent = source.selectedOptions[0]?.textContent.trim() || '—';
    previewValue('side').textContent = side;
    previewValue('alignment').textContent = Number.isFinite(alignment.anchor_s)
      ? `${Number(alignment.anchor_s).toFixed(3)} 秒` : (alignment.reason || '未對齊');
  }

  function updateViewButtons() {
    const hasResult = !!analysis?.skeleton_url;
    resultPlaceholder.hidden = hasResult;
    resultPlayer.hidden = !hasResult;
    resultNote.textContent = analysis && !hasResult ? (analysis.skeleton_error
      ? `骨架影片產生失敗：${analysis.skeleton_error}` : '骨架影片未產生，請重新分析影片。')
      : hasResult ? '' : '尚未分析；請開啟分析設定。';
    modalStatus.textContent = analysis && !hasResult ? resultNote.textContent : '';
  }
  function setView(view) {
    if (view === 'result' && analysis?.skeleton_url) {
      if (analysis.skeleton_url !== resultLoaded) {
        resultPlayer.pause();
        resultPlayer.src = analysis.skeleton_url;
        resultPlayer.load();
        resultLoaded = analysis.skeleton_url;
      }
    } else {
      const src = source.selectedOptions[0]?.dataset.videoUrl;
      if (src && src !== sourceLoaded) {
        player.pause();
        player.src = src;
        player.load();
        sourceLoaded = src;
      }
    }
    updateViewButtons();
    drawOverlay();
  }

  // 骨架影片只在分析區間內播放。
  function keepPlayerInAnalyzedRange() {
    if (!analysis) return;
    const end = Math.min(analysis.analysis_end_s, Number.isFinite(resultPlayer.duration) ? resultPlayer.duration : Infinity);
    if (resultPlayer.currentTime > end + .02) { resultPlayer.pause(); resultPlayer.currentTime = end; }
  }
  function chooseVideo() {
    sourceLoaded = null;
    clearAnalysis();
    setView('frame');
    status.textContent = '等待分析';
    modalStatus.textContent = '';
    roi = null;
    overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
    loadSaved();
  }
  source.addEventListener('change', chooseVideo);

  const side = panel.querySelector('.video-joint-side');
  const jobControls = [source, side, selectButton, button];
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
  async function waitForJob(job, operation) {
    rememberJob({ ...job, operation, source: source.value });
    while (job.state !== 'done' && job.state !== 'error') {
      const percent = Math.max(0, Math.min(100, Number(job.progress) || 0));
      const message = `${jobMessages[job.stage] || jobMessages.queued} 預估 ${percent}%`;
      progress.querySelector('progress').value = percent;
      progressLabel.textContent = message;
      status.textContent = message;
      rememberJob({ ...job, operation, source: source.value });
      window.dispatchEvent(new Event('video-job-update'));
      await new Promise(resolve => setTimeout(resolve, 1500));
      job = { ...job, ...await jobResponse(job.status_url) };
    }
    rememberJob(null);
    window.dispatchEvent(new Event('video-job-update'));
    if (job.state === 'error') throw new Error(job.error || '影片分析失敗。');
  }

  async function runJob(operation, submit) {
    jobControls.forEach(control => { control.disabled = true; });
    progress.hidden = false;
    progressLabel.textContent = '正在送出影片作業…';
    modalStatus.textContent = '';
    try {
      const job = await submit();
      await waitForJob(job, operation);
      const result = await jobResponse(source.selectedOptions[0].dataset.savedUrl);
      if (result.side) side.value = result.side;
      roi = null;
      showResult(result);
      status.textContent = operation === 'align' ? 'EMG 對齊已更新。' : `分析完成，已儲存 ${result.cycles.length} 個完整圈。`;
      if (operation === 'pose' && result.skeleton_url) bootstrap.Modal.getInstance(settingsModal)?.hide();
    } catch (error) {
      status.textContent = error.message;
      modalStatus.textContent = error.message;
    } finally {
      progress.hidden = true;
      jobControls.forEach(control => { control.disabled = false; });
    }
  }

  panel.querySelector('.video-joint-side').addEventListener('change', () => {
    status.textContent = '已切換側別，請重新分析'; modalStatus.textContent = status.textContent; drawOverlay();
  });

  function pointerPosition(event) {
    const rect = overlay.getBoundingClientRect();
    return [Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
      Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))];
  }
  function selectedRectangle(a, b) {
    return { x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]),
      w: Math.abs(a[0] - b[0]), h: Math.abs(a[1] - b[1]) };
  }
  selectButton.addEventListener('click', () => {
    setView('frame');
    player.pause();
    overlay.style.pointerEvents = 'auto';
    overlay.style.cursor = 'crosshair';
    status.textContent = '在原影片上拖曳框選病人全身';
    modalStatus.textContent = status.textContent;
  });
  overlay.addEventListener('pointerdown', event => {
    if (overlay.style.pointerEvents !== 'auto') return;
    dragStart = pointerPosition(event);
    overlay.setPointerCapture(event.pointerId);
  });
  overlay.addEventListener('pointermove', event => {
    if (!dragStart) return;
    draft = selectedRectangle(dragStart, pointerPosition(event));
    drawOverlay();
  });
  overlay.addEventListener('pointerup', event => {
    if (!dragStart) return;
    draft = selectedRectangle(dragStart, pointerPosition(event));
    dragStart = null;
    if (draft.w >= .04 && draft.h >= .04) {
      roi = draft;
      status.textContent = '已框選病人，可開始分析';
    } else status.textContent = '框選範圍太小，請重新框選';
    modalStatus.textContent = status.textContent;
    draft = null;
    overlay.style.pointerEvents = 'none';
    overlay.style.cursor = 'default';
    drawOverlay();
  });

  // 在原片上畫出病人框選範圍（座標為 0–1 的相對比例）。
  function drawOverlay() {
    const rect = player.getBoundingClientRect();
    overlay.width = Math.round(rect.width);
    overlay.height = Math.round(rect.height);
    const ctx = overlay.getContext('2d');
    const box = draft || roi;
    if (box) {
      ctx.strokeStyle = color('--video-roi'); ctx.lineWidth = 3;
      ctx.strokeRect(box.x * overlay.width, box.y * overlay.height,
        box.w * overlay.width, box.h * overlay.height);
    }
  }

  player.addEventListener('timeupdate', drawOverlay);
  player.addEventListener('seeked', drawOverlay);
  player.addEventListener('play', () => {
    const tick = () => { if (!player.paused) { drawOverlay(); requestAnimationFrame(tick); } };
    requestAnimationFrame(tick);
  });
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
  if (window.ResizeObserver) new ResizeObserver(drawOverlay).observe(player);
  const settingsModal = panel.querySelector('#video-analysis-settings-modal');
  settingsModal.addEventListener('shown.bs.modal', drawOverlay);
  settingsModal.addEventListener('hide.bs.modal', () => player.pause());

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

  function showResult(result) {
    analysis = result;
    updatePreview();
    setView('result');
    showPlaceholders(false);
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
    renderRideSummary(); renderPostureSummary(); drawOverlay();
  }

  // 載入上次分析；骨架影片遺失但資料完整時自動重新產生。
  async function loadSaved({ restore = true } = {}) {
    const option = source.selectedOptions[0];
    if (!option) return;
    const currentRequest = requestId;
    status.textContent = '正在載入上次分析…';
    try {
      const response = await fetch(option.dataset.savedUrl, { cache: 'no-store' });
      if (currentRequest !== requestId) return;
      if (response.status === 404) { status.textContent = '等待分析'; return; }
      if (!response.ok) throw new Error(`載入上次分析失敗（${response.status}）`);
      const result = await response.json();
      if (currentRequest !== requestId) return;
      if (result.side) panel.querySelector('.video-joint-side').value = result.side;
      roi = null;
      showResult(result);
      const when = result.saved_at ? new Date(result.saved_at * 1000).toLocaleString('zh-TW', { hour12: false }) : '';
      status.textContent = `已載入上次分析${when ? `（${when}）` : ''}`;
      if (restore && result.can_restore_skeleton) {
        const body = new URLSearchParams({ csrf: panel.dataset.csrf, restore: '1' });
        await runJob('restore', () => jobResponse(option.dataset.analysisUrl, { method: 'POST', body }));
      }
    } catch (error) {
      if (currentRequest === requestId) status.textContent = error.message || '載入上次分析失敗';
    }
  }

  button.addEventListener('click', () => {
    if (!roi) { status.textContent = '請先在側面影片上框選病人'; modalStatus.textContent = status.textContent; return; }
    requestId += 1;
    const body = new URLSearchParams({ csrf: panel.dataset.csrf, side: side.value });
    Object.entries(roi).forEach(([key, value]) => body.set(`roi_${key}`, value.toFixed(4)));
    runJob('pose', () => jobResponse(source.selectedOptions[0].dataset.analysisUrl, { method: 'POST', body }));
  });

  let pendingJob;
  try { pendingJob = JSON.parse(sessionStorage.getItem(jobStorageKey)); } catch {  }
  if (pendingJob && [...source.options].some(option => option.value === pendingJob.source)) {
    source.value = pendingJob.source;
    setView('frame');
    runJob(pendingJob.operation, async () => {
      try {
        return { ...pendingJob, ...await jobResponse(pendingJob.status_url) };
      } catch (error) {
        rememberJob(null);
        await loadSaved({ restore: false });
        throw error;
      }
    });
  } else {
    chooseVideo();
  }
});
