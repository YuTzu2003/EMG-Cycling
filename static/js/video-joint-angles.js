document.querySelectorAll('.video-joint-analysis').forEach(panel => {
  const source = panel.querySelector('.video-joint-source');
  const button = panel.querySelector('.video-joint-run');
  const selectButton = panel.querySelector('.video-patient-select');
  const status = panel.querySelector('.video-joint-status');
  const ankleTarget = panel.querySelector('.video-ankle-chart');
  const player = panel.querySelector('.video-joint-player');
  const overlay = panel.querySelector('.video-joint-overlay');
  const summaryTarget = panel.querySelector('.video-summary-cards');
  const postureTarget = panel.querySelector('.video-posture-summary');
  const anchorInput = panel.querySelector('.video-emg-anchor');
  const alignmentTarget = panel.querySelector('.video-emg-alignment');
  const emgMessage = panel.querySelector('.video-emg-message');
  const emgTable = panel.querySelector('.video-emg-table');
  const adjustPanel = panel.querySelector('.video-emg-adjust');
  anchorInput.addEventListener('input', () => { anchorInput.dataset.autofilled = 'false'; });
  const color = name => getComputedStyle(panel).getPropertyValue(name).trim();
  const kneeFlexion = angle => angle == null ? null : 180 - angle;
  let ankleChart, analysis, roi, dragStart, draft, requestId = 0;
  let currentCycleText = '尚未分析', currentKneeText = '膝彎曲角度 —';

  // Heatmap, polar chart and its picker belong to one EMG result; never leave a previous one on screen.
  // Same rule as the EMG analysis: this cycle's lowest points are 180°, the
  // measured ankle track (analysis.crank) gives the angle in between.
  function crankAngleAt(time, [start, end]) {
    const track = analysis?.crank;
    const interp = x => {
      const t = track.t, a = track.angle;
      let hi = t.findIndex(value => value >= x);
      if (hi <= 0) return a[Math.max(hi, 0)] ?? a[a.length - 1];
      return a[hi - 1] + (a[hi] - a[hi - 1]) * (x - t[hi - 1]) / (t[hi] - t[hi - 1]);
    };
    let progress = (time - start) / (end - start);
    if (track?.t?.length) {
      // Same acceptance test as the EMG analysis (cycle_angles), so the readout
      // and the EMG curves always use the same angle for a cycle.
      const near = track.t.flatMap((value, index) => value >= start - .1 && value <= end + .1 ? [index] : []);
      let ok = near.length >= 8;
      for (let k = 1; ok && k < near.length; k += 1) {
        const i = near[k], j = near[k - 1];
        ok = track.t[i] - track.t[j] <= .3 && track.angle[i] - track.angle[j] > -10;
      }
      const a = interp(start), b = interp(end);
      if (ok && Math.abs(b - a - 360) < 60) progress = (interp(time) - a) / (b - a);
    }
    return (180 + 360 * Math.min(Math.max(progress, 0), 1)) % 360;
  }
  function clearEmgCharts() {
    emgTable.replaceChildren();
    for (const selector of ['.video-emg-heatmap', '.video-emg-polar']) {
      const node = panel.querySelector(selector);
      if (node && window.echarts) echarts.getInstanceByDom(node)?.clear();
    }
    panel.querySelector('.video-emg-polar-select')?.remove();
  }
  function clearAnalysis() {
    requestId += 1;
    analysis = null;
    summaryTarget.replaceChildren();
    postureTarget.replaceChildren();
    clearEmgCharts();
    emgMessage.textContent = '需要影片與 EMG 對齊後才能分析。';
    ankleChart?.clear();
    currentCycleText = '尚未分析';
    currentKneeText = '膝彎曲角度 —';
  }

  const METHOD_LABELS = { pedal_count: '踏板圈數自動對齊', video_creation_time: '影片建立時間粗略對齊',
    manual: '手動對齊', none: '未對齊' };
  const CONFIDENCE_LABELS = { high: '可信度高', medium: '可信度中', low: '可信度低', user: '手動', none: '' };
  let alignment = {};

  function renderVideoEmg(result) {
    alignment = result.emg_alignment || {};
    const label = [METHOD_LABELS[alignment.method] || alignment.method, CONFIDENCE_LABELS[alignment.confidence]]
      .filter(Boolean).join('・');
    const pedalDetail = alignment.method === 'pedal_count' && Number.isFinite(alignment.anchor_s)
      ? `保留影片 0 秒對應 EMG ${Number(alignment.anchor_s).toFixed(3)} 秒；`
        + `模型估計時間不確定度約 ±${Math.round((alignment.uncertainty_s || 0) * 1000)} ms，未經獨立同步訊號驗證。`
        + (alignment.confidence === 'medium' ? '相鄰一圈仍可能錯配，請核對同步事件。' : '')
      : null;
    alignmentTarget.textContent = `${label ? `【${label}】` : ''}${pedalDetail || alignment.reason || '需要 EMG 對齊'}`;
    alignmentTarget.classList.toggle('text-danger', !Number.isFinite(alignment.anchor_s));
    // Mirror the anchor actually in use; an empty field means "automatic".
    anchorInput.value = Number.isFinite(alignment.anchor_s) ? Number(alignment.anchor_s).toFixed(3) : '';
    anchorInput.dataset.autofilled = alignment.method === 'manual' ? 'false' : 'true';
    // Open the adjust panel only when automatic alignment could not decide.
    adjustPanel.open = !Number.isFinite(alignment.anchor_s);
    clearEmgCharts();
    if (!result.emg_cycles) {
      emgMessage.textContent = result.emg_error || alignment.reason || '需要影片與 EMG 對齊後才能分析。';
      return;
    }
    const report = result.emg_cycles;
    const summary = report.summary || [];
    const rate = Number.isFinite(report.sync.fs_real_hz) ? `；EMG 實際取樣率 ${report.sync.fs_real_hz.toFixed(2)} Hz` : '';
    emgMessage.textContent = `影片 BDC 週期 ${report.sync.valid_cycles} 圈；RMS 單位 mV${rate}。${summary.length ? '' : ' 起終區間各需至少兩圈才能計算比較。'}`;
    const table = document.createElement('table');
    table.className = 'table table-sm';
    const header = table.createTHead().insertRow();
    ['肌肉', '前段 RMS mV', '後段 RMS mV', 'RMS 變化 %', 'MDF 變化 Hz', '活化區間（前段）', '活化區間（後段）', '活化比例 %',
      'RMS 斜率 %/min', 'MDF 斜率 Hz/min', 'p (EMG)', 'p (MDF)'].forEach(label => {
      const cell = document.createElement('th'); cell.textContent = label; header.append(cell);
    });
    const fmt = (value, digits = 2) => value == null || !Number.isFinite(Number(value)) ? '—' : Number(value).toFixed(digits);
    const interval = (row, suffix) => row[`active_onset_deg${suffix}`] == null || row[`active_offset_deg${suffix}`] == null ? '—'
      : `${fmt(row[`active_onset_deg${suffix}`], 0)}°–${fmt(row[`active_offset_deg${suffix}`], 0)}°`;
    const body = table.createTBody();
    summary.forEach(row => {
      const tr = body.insertRow();
      [row.location_zh || row.channel_label, fmt(row.rms_mv_start, 3), fmt(row.rms_mv_end, 3),
        fmt(row.rms_change_percent), fmt(row.mdf_change_hz), interval(row, '_start'), interval(row, '_end'),
        fmt(row.active_duty_pct, 1), fmt(row.rms_slope_percent_per_min), fmt(row.mdf_slope_hz_per_min),
        fmt(row.p_mean, 4), fmt(row.p_mdf, 4)].forEach(value => {
        const td = tr.insertCell(); td.textContent = value;
      });
    });
    emgTable.replaceChildren(table);
    if (!window.echarts || !report.profiles?.length) return;
    const channels = [...new Set(report.profiles.map(row => row.channel))];
    // Chinese muscle names from the summary rows (location_zh), raw column as fallback.
    const names = Object.fromEntries((report.cycles || []).concat(summary)
      .filter(row => row.channel && row.location_zh).map(row => [row.channel, row.location_zh]));
    const muscleName = channel => names[channel] || channel;
    const leg = report.sync?.video_reference_side === 'L' ? '左' : '右';
    const phaseName = `曲柄角度 °（0 = ${leg}腳上死點，180 = ${leg}腳下死點）`;
    const bins = report.settings.bins;
    const heat = panel.querySelector('.video-emg-heatmap');
    const heatChart = echarts.getInstanceByDom(heat) || echarts.init(heat);
    heatChart.setOption({
      title: { text: 'EMG 曲柄角度熱圖', subtext: '顏色 = 該肌肉在這個角度的平均活化，相對它自己整圈最高點的 %（100% = 該肌肉最用力的角度）', left: 'center' },
      tooltip: { formatter: params => `${muscleName(channels[params.value[1]])}<br>${Math.round(params.value[0] * 360 / bins)}°–${Math.round((params.value[0] + 1) * 360 / bins)}°：自身峰值的 ${fmt(params.value[2], 1)}%` },
      grid: { left: 130, right: 80, top: 80, bottom: 70 },
      xAxis: { type: 'category', name: phaseName, nameLocation: 'middle', nameGap: 35,
        data: Array.from({ length: bins }, (_, k) => `${Math.round(k * 360 / bins)}°`) },
      yAxis: { type: 'category', data: channels.map(muscleName) },
      visualMap: { min: 0, max: 100, calculable: true, orient: 'vertical', right: 0, top: 80, text: ['100%', '0%'] },
      series: [{ type: 'heatmap', data: report.profiles.filter(row => row.phase === 'all').map(row =>
        [Math.max(0, Math.min(bins - 1, Math.floor(row.angle_deg * bins / 360))), channels.indexOf(row.channel), row.mean_percent]) }]
    }, true);
    const polar = panel.querySelector('.video-emg-polar');
    let picker = panel.querySelector('.video-emg-polar-select');
    if (!picker) {
      picker = document.createElement('select');
      picker.className = 'form-select form-select-sm video-emg-polar-select';
      picker.style.maxWidth = '260px';
      picker.setAttribute('aria-label', '圓形圖肌肉');
      polar.before(picker);
    }
    const previous = picker.value;
    picker.replaceChildren(...channels.map(channel => new Option(muscleName(channel), channel)));
    if (channels.includes(previous)) picker.value = previous;
    const polarChart = echarts.getInstanceByDom(polar) || echarts.init(polar);
    const drawPolar = () => {
      const selected = picker.value;
      polarChart.setOption({
        title: { text: `曲柄角度圓形圖：${muscleName(selected)}` }, legend: { top: 35 },
        tooltip: { trigger: 'item', formatter: params => `${params.seriesName}：自身峰值的 ${fmt(params.value[0], 1)}%（${fmt(params.value[1] % 360, 1)}°）` },
        polar: { radius: '65%' }, angleAxis: { type: 'value', min: 0, max: 360, interval: 45, startAngle: 90, clockwise: true, axisLabel: { formatter: '{value}°' } },
        radiusAxis: { min: 0, max: 100 },
        series: [['start', '前段'], ['end', '後段']].map(([phase, name]) => {
          const points = report.profiles.filter(row => row.channel === selected && row.phase === phase)
            .map(row => [row.mean_percent, row.angle_deg]);
          if (points.length) points.push([points[0][0], points[0][1] + 360]);
          return { name, type: 'line', coordinateSystem: 'polar', showSymbol: false, data: points };
        })
      }, true);
    };
    picker.onchange = drawPolar;
    drawPolar();
  }
  function keepPlayerInAnalyzedRange() {
    if (!analysis) return;
    const start = analysis.analysis_start_s, end = analysis.analysis_end_s;
    if (player.currentTime < start - .02) player.currentTime = start;
    else if (player.currentTime > end + .02) {
      player.pause();
      player.currentTime = end;
    }
  }
  function chooseVideo() {
    player.src = source.selectedOptions[0].dataset.videoUrl;
    clearAnalysis();
    anchorInput.value = '';
    anchorInput.dataset.autofilled = 'false';
    status.textContent = '等待分析';
    roi = null;
    overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
    loadSaved();
  }
  source.addEventListener('change', chooseVideo);

  // Re-align from the saved video cycles: fast, no pose tracking. One request
  // at a time, so the screen and the saved report always match.
  const adjustButtons = [...panel.querySelectorAll('.video-emg-adjust button')];
  async function realign(anchor) {
    if (!analysis) { status.textContent = '請先分析影片'; return; }
    if (adjustButtons.some(control => control.disabled)) return;
    adjustButtons.forEach(control => { control.disabled = true; });
    const url = new URL(source.selectedOptions[0].dataset.alignUrl, location.href);
    if (anchor != null) url.searchParams.set('anchor_s', Number(anchor).toFixed(3));
    const currentRequest = requestId;
    alignmentTarget.textContent = '正在重新對齊…';
    try {
      const response = await fetch(url);
      const result = await response.json();
      if (currentRequest !== requestId) return;
      if (!response.ok) throw new Error(result.error || '重新對齊失敗');
      renderVideoEmg(result);
    } catch (error) {
      if (currentRequest === requestId) alignmentTarget.textContent = error.message;
    } finally {
      adjustButtons.forEach(control => { control.disabled = false; });
    }
  }
  panel.querySelectorAll('[data-anchor-shift]').forEach(control => control.addEventListener('click', () => {
    const current = Number(anchorInput.value);
    const choices = (alignment.alternatives || []).map(Number).filter(Number.isFinite);
    if (!Number.isFinite(current) || choices.length < 2) { alignmentTarget.textContent = '沒有可用的相鄰圈候選，請手動輸入秒數。'; return; }
    const period = (Math.max(...choices) - Math.min(...choices)) / 2;
    realign(current + Number(control.dataset.anchorShift) * period);
  }));
  panel.querySelector('[data-anchor-apply]').addEventListener('click', () => {
    const value = Number(anchorInput.value);
    if (anchorInput.value.trim() === '' || !Number.isFinite(value)) { alignmentTarget.textContent = '請輸入對齊秒數'; return; }
    realign(value);
  });
  panel.querySelector('[data-anchor-auto]').addEventListener('click', () => realign(null));
  panel.querySelector('.video-joint-side').addEventListener('change', () => {
    clearAnalysis(); status.textContent = '已切換側別，請重新分析'; drawOverlay();
  });
  chooseVideo();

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
    player.pause();
    overlay.style.pointerEvents = 'auto';
    overlay.style.cursor = 'crosshair';
    status.textContent = '在影片上拖曳框選病人全身';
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
      roi = draft; clearAnalysis();
      status.textContent = '已框選病人，可開始分析';
    } else status.textContent = '框選範圍太小，請重新框選';
    draft = null;
    overlay.style.pointerEvents = 'none';
    overlay.style.cursor = 'default';
    drawOverlay();
  });

  function nearestRow(rows, time) {
    let left = 0, right = rows.length;
    while (left < right) {
      const middle = (left + right) >> 1;
      if (rows[middle][0] < time) left = middle + 1;
      else right = middle;
    }
    if (left === 0) return rows[0];
    if (left === rows.length) return rows[rows.length - 1];
    return time - rows[left - 1][0] <= rows[left][0] - time ? rows[left - 1] : rows[left];
  }

  function roundedRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function drawHud(ctx) {
    if (!overlay.height || !overlay.width) return;
    const fontSize = Math.max(11, Math.round(overlay.height * 0.028));
    const pad = Math.round(fontSize * 0.55);
    const gap = Math.round(fontSize * 1.35);
    ctx.font = `400 ${fontSize}px "Segoe UI", system-ui, sans-serif`;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    const boxW = Math.max(ctx.measureText(currentCycleText).width,
                          ctx.measureText(currentKneeText).width) + pad * 2;
    const boxH = gap + fontSize + pad * 1.2;
    const x = overlay.width - boxW - pad;
    const y = pad;
    ctx.fillStyle = 'rgba(15, 23, 42, 0.62)';
    roundedRect(ctx, x, y, boxW, boxH, Math.min(10, pad));
    ctx.fill();
    ctx.fillStyle = '#ffffff';
    ctx.fillText(currentCycleText, x + pad, y + pad * 0.8);
    ctx.fillText(currentKneeText, x + pad, y + pad * 0.8 + gap);
  }

  // Current crank angle next to the ankle: a small dial (0° = TDC at the top,
  // turning clockwise) and the value, kept inside the video frame.
  function drawAnkleAngle(ctx, ankle, crank) {
    const ax = ankle[0] * overlay.width, ay = ankle[1] * overlay.height;
    const fontSize = Math.max(12, Math.round(overlay.height * 0.032));
    const radius = Math.round(fontSize * .75), pad = Math.round(fontSize * .4);
    const text = `曲柄 ${crank.toFixed(0)}°`;
    ctx.font = `600 ${fontSize}px "Segoe UI", system-ui, sans-serif`;
    const width = radius * 2 + pad * 3 + ctx.measureText(text).width;
    const height = Math.max(radius * 2, fontSize) + pad * 2;
    let x = ax + 14, y = ay - height - 10;
    if (x + width > overlay.width - 4) x = ax - 14 - width;
    if (y < 4) y = ay + 10;
    x = Math.max(4, x); y = Math.min(Math.max(4, y), overlay.height - height - 4);
    ctx.save();
    ctx.fillStyle = 'rgba(15, 23, 42, 0.72)';
    roundedRect(ctx, x, y, width, height, Math.min(8, pad * 2));
    ctx.fill();
    const cx = x + pad + radius, cy = y + height / 2;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.7)'; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.arc(cx, cy, radius, 0, Math.PI * 2); ctx.stroke();
    const theta = (crank - 90) * Math.PI / 180;     // 0° points up, clockwise
    ctx.strokeStyle = '#ffd100'; ctx.lineWidth = 2.5;
    ctx.beginPath(); ctx.moveTo(cx, cy);
    ctx.lineTo(cx + radius * Math.cos(theta), cy + radius * Math.sin(theta)); ctx.stroke();
    ctx.fillStyle = '#ffffff'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
    ctx.fillText(text, cx + radius + pad, cy + 1);
    ctx.restore();
  }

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
    if (!analysis || !analysis.rows.length) {
      if (analysis) drawHud(ctx);
      return;
    }
    const row = nearestRow(analysis.rows, player.currentTime);
    const fresh = Math.abs(row[0] - player.currentTime) <= .25;
    if (fresh) {
      const points = row[4];
      ctx.strokeStyle = color('--video-skeleton');
      ctx.fillStyle = color('--video-skeleton');
      ctx.lineWidth = 3;
      [['hip', 'knee'], ['knee', 'ankle']].forEach(([a, b]) => {
        if (!points[a] || !points[b]) return;
        ctx.beginPath();
        ctx.moveTo(points[a][0] * overlay.width, points[a][1] * overlay.height);
        ctx.lineTo(points[b][0] * overlay.width, points[b][1] * overlay.height);
        ctx.stroke();
      });
      Object.values(points).forEach(p => {
        ctx.beginPath();
        ctx.arc(p[0] * overlay.width, p[1] * overlay.height, 4, 0, Math.PI * 2);
        ctx.fill();
      });
      const cycleIndex = analysis.cycles.findIndex(([a, b]) => a <= player.currentTime && player.currentTime < b);
      const crank = cycleIndex >= 0 ? crankAngleAt(player.currentTime, analysis.cycles[cycleIndex]) : null;
      currentCycleText = cycleIndex >= 0
        ? `原影片第 ${cycleIndex + (analysis.first_cycle_number || 2)} 圈${crank == null ? '' : `・曲柄 ${crank.toFixed(0)}°`}`
        : '週期間隔';
      if (crank != null && points.ankle) drawAnkleAngle(ctx, points.ankle, crank);
      const flexion = kneeFlexion(row[2]);
      currentKneeText = flexion == null ? '膝彎曲角度 —' : `膝彎曲角度 ${flexion.toFixed(2)}°`;
    } else {
      currentCycleText = '—';
      currentKneeText = '膝彎曲角度 —';
    }
    drawHud(ctx);
  }

  player.addEventListener('timeupdate', () => { keepPlayerInAnalyzedRange(); drawOverlay(); });
  player.addEventListener('seeked', () => { keepPlayerInAnalyzedRange(); drawOverlay(); });
  player.addEventListener('loadedmetadata', keepPlayerInAnalyzedRange);
  player.addEventListener('play', () => {
    if (analysis && player.currentTime >= analysis.analysis_end_s - .02)
      player.currentTime = analysis.analysis_start_s;
    keepPlayerInAnalyzedRange();
    const tick = () => { if (!player.paused) { drawOverlay(); requestAnimationFrame(tick); } };
    requestAnimationFrame(tick);
  });
  if (window.ResizeObserver) new ResizeObserver(drawOverlay).observe(player);

  function summaryCard(label, value, hint) {
    const card = document.createElement('div');
    card.className = 'video-summary-card';
    const l = document.createElement('span'); l.className = 'video-summary-label'; l.textContent = label;
    const v = document.createElement('strong'); v.className = 'video-summary-value'; v.textContent = value;
    card.append(l, v);
    if (hint) {
      const h = document.createElement('span'); h.className = 'video-summary-hint'; h.textContent = hint;
      card.append(h);
    }
    return card;
  }

  function renderRideSummary() {
    summaryTarget.replaceChildren();
    const cycles = analysis.cycles || [];
    const rows = analysis.rows || [];
    if (!cycles.length) {
      const empty = document.createElement('p');
      empty.className = 'video-summary-empty';
      empty.textContent = '這段影片沒有找到完整的踩踏週期。';
      summaryTarget.append(empty);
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
    const avgHip = hipTravels.length ? hipTravels.reduce((a, b) => a + b, 0) / hipTravels.length : null;
    const hipScore = avgHip == null ? ['—', ''] :
      avgHip < 15 ? ['✓ 穩定', '騎乘時髖部位置相對固定'] :
      avgHip < 30 ? ['△ 中等', '騎乘時髖部略有上下擺動'] :
                    ['! 較大', '騎乘時髖部上下擺動明顯，建議調整坐墊高度'];
    summaryTarget.append(
      summaryCard('完成圈數', `${cycles.length} 圈`, `已略過原影片第 1 圈；分析長度 ${totalDur.toFixed(1)} 秒`),
      summaryCard('平均踏頻', cadence == null ? '—' : `${cadence.toFixed(0)} 轉／分鐘`,
                  cadence == null ? '' : cadence >= 60 ? '節奏平穩' : '節奏較慢'),
      summaryCard('膝彎曲角度範圍',
                  (minKnee == null || maxKnee == null) ? '—' : `${minKnee.toFixed(2)}° ～ ${maxKnee.toFixed(2)}°`,
                  '最淺 ～ 最深；0° 為伸直'),
      summaryCard('髖部穩定度', hipScore[0], hipScore[1]),
    );
  }

  function renderPostureSummary() {
    postureTarget.replaceChildren();
    const heading = document.createElement('div');
    heading.className = 'video-analysis-section-head';
    heading.innerHTML = '<h4>每圈最大膝彎曲角度</h4><p>彎曲角度＝180°－膝夾角；數字越大、長條越高，代表彎曲越深。圈號沿用原影片，已略過第 1 圈。</p>';
    postureTarget.append(heading);
    const cycles = analysis.cycles || [];
    const perCycle = cycles.map(([start, end]) => {
      const angles = analysis.rows.filter(r => start <= r[0] && r[0] < end)
                                   .map(r => kneeFlexion(r[2])).filter(v => v != null);
      return angles.length ? { min: Math.min(...angles), max: Math.max(...angles),
                               mean: angles.reduce((a, b) => a + b, 0) / angles.length }
                           : null;
    });
    const maxima = perCycle.map(c => c?.max).filter(v => v != null);
    if (!maxima.length) {
      const empty = document.createElement('p');
      empty.className = 'video-summary-empty';
      empty.textContent = '這段影片沒有可計算的膝角資料。';
      postureTarget.append(empty); return;
    }
    const scaleMax = Math.max(10, Math.ceil(Math.max(...maxima) / 10) * 10);
    const grid = document.createElement('div');
    grid.className = 'video-depth-bars';
    // Highlight the deepest and shallowest cycles.
    const top = Math.max(...maxima), bottom = Math.min(...maxima);
    perCycle.forEach((c, i) => {
      const bar = document.createElement('div');
      bar.className = 'video-depth-bar' + (c && maxima.length > 1
        ? (c.max === top ? ' is-max' : c.max === bottom ? ' is-min' : '') : '');
      if (!c) {
        bar.innerHTML = `<span class="video-depth-num">${i + (analysis.first_cycle_number || 2)}</span><span class="video-depth-fill" style="height:0"></span><span class="video-depth-value">—</span>`;
      } else {
        const ratio = c.max / scaleMax * 100;
        bar.innerHTML = `<span class="video-depth-num">${i + (analysis.first_cycle_number || 2)}</span>` +
                        `<span class="video-depth-fill" style="height:${Math.max(0, ratio).toFixed(1)}%"></span>` +
                        `<span class="video-depth-value">${c.max.toFixed(2)}°</span>`;
      }
      grid.append(bar);
    });
    postureTarget.append(grid);
    const mean = maxima.reduce((a, b) => a + b, 0) / maxima.length;
    const variability = Math.sqrt(maxima.reduce((s, v) => s + (v - mean) ** 2, 0) / maxima.length);
    const narrative = document.createElement('p');
    narrative.className = 'video-summary-narrative';
    const stability = variability < 3 ? '非常穩定' : variability < 6 ? '尚稱穩定' : '不太一致';
    const numberOf = value => perCycle.findIndex(c => c?.max === value) + (analysis.first_cycle_number || 2);
    narrative.textContent = `每圈最大膝彎曲角度平均 ${mean.toFixed(2)}°，圈間標準差 ${variability.toFixed(2)}°，表示踩踏深度${stability}。`
      + (maxima.length > 1 ? `最大：第 ${numberOf(top)} 圈 ${top.toFixed(2)}°（紅）；最小：第 ${numberOf(bottom)} 圈 ${bottom.toFixed(2)}°（藍）。` : '')
      + `長條以 0° 為起點，上限為 ${scaleMax}°。`;
    postureTarget.append(narrative);
  }

  // Show one analysis result (fresh or saved) in every panel of the video page.
  function showResult(result) {
    analysis = result;
    renderVideoEmg(result);
    player.pause();
    player.src = result.clip_url;
    player.load();
    if (!ankleChart) {
      ankleChart = echarts.init(ankleTarget);
      if (window.ResizeObserver) new ResizeObserver(() => ankleChart.resize()).observe(ankleTarget);
      ankleChart.getZr().on('click', event => {
        if (!analysis || !ankleChart.containPixel('grid', [event.offsetX, event.offsetY])) return;
        const time = ankleChart.convertFromPixel({ xAxisIndex: 0 }, [event.offsetX, event.offsetY])[0];
        if (Number.isFinite(time)) player.currentTime = Math.max(analysis.analysis_start_s,
          Math.min(analysis.analysis_end_s, time));
      });
    }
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

  // Bring back the last saved analysis of the selected video.
  async function loadSaved() {
    const option = source.selectedOptions[0];
    if (!option) return;
    const currentRequest = requestId;
    try {
      const response = await fetch(new URL(option.dataset.savedUrl, location.href));
      if (!response.ok || currentRequest !== requestId) return;
      const result = await response.json();
      if (currentRequest !== requestId) return;
      if (result.side) panel.querySelector('.video-joint-side').value = result.side;
      if (result.roi) roi = result.roi;
      showResult(result);
      const when = result.saved_at ? new Date(result.saved_at * 1000).toLocaleString('zh-TW', { hour12: false }) : '';
      status.textContent = `已載入上次分析${when ? `（${when}）` : ''}：${result.cycles.length} 個完整圈。重新框選後可再分析。`;
    } catch (error) { /* no saved analysis: keep the empty state */ }
  }

  button.addEventListener('click', async () => {
    if (!roi) { status.textContent = '請先在側面影片上框選病人'; return; }
    clearAnalysis();
    const currentRequest = requestId;
    button.disabled = true;
    adjustButtons.forEach(control => { control.disabled = true; });
    status.textContent = '正在分析影片影格，請稍候…';
    try {
      const url = new URL(source.selectedOptions[0].dataset.analysisUrl, location.href);
      url.searchParams.set('side', panel.querySelector('.video-joint-side').value);
      if (anchorInput.value.trim() !== '' && anchorInput.dataset.autofilled !== 'true') {
        url.searchParams.set('anchor_s', anchorInput.value.trim());
      }
      Object.entries(roi).forEach(([key, value]) => url.searchParams.set(`roi_${key}`, value.toFixed(4)));
      const response = await fetch(url);
      const result = await response.json();
      if (currentRequest !== requestId) return;
      if (!response.ok) throw new Error(result.error || '影片分析失敗');
      showResult(result);
      status.textContent = `分析完成：已略過原影片第 1 圈，保留 ${result.cycles.length} 個完整圈、${result.sampled_frames} 個有效影格。結果已儲存。`;
    } catch (error) {
      if (currentRequest === requestId) status.textContent = error.message;
    } finally {
      button.disabled = false;
      adjustButtons.forEach(control => { control.disabled = false; });
    }
  });
});
