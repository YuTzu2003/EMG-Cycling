document.querySelectorAll('.video-joint-analysis').forEach(panel => {
  const source = panel.querySelector('.video-joint-source');
  const button = panel.querySelector('.video-joint-run');
  const selectButton = panel.querySelector('.video-patient-select');
  const status = panel.querySelector('.video-joint-status');
  const ankleTarget = panel.querySelector('.video-ankle-chart');
  const player = panel.querySelector('.video-joint-player');
  const overlay = panel.querySelector('.video-joint-overlay');
  const anchor = panel.querySelector('.video-emg-anchor');
  const summaryTarget = panel.querySelector('.video-summary-cards');
  const postureTarget = panel.querySelector('.video-posture-summary');
  const emgTarget = panel.querySelector('.video-emg-summary');
  const anchorHelp = panel.querySelector('.video-emg-anchor-help');
  const color = name => getComputedStyle(panel).getPropertyValue(name).trim();
  const kneeFlexion = angle => angle == null ? null : 180 - angle;
  let ankleChart, analysis, roi, dragStart, draft, requestId = 0;
  let currentCycleText = '尚未分析', currentKneeText = '膝彎曲角度 —';

  function clearAnalysis() {
    requestId += 1;
    analysis = null;
    summaryTarget.replaceChildren();
    postureTarget.replaceChildren();
    emgTarget.replaceChildren();
    ankleChart?.clear();
    currentCycleText = '尚未分析';
    currentKneeText = '膝彎曲角度 —';
    if (anchor) { anchor.value = ''; anchor.oninput = null; }
    if (anchorHelp) anchorHelp.textContent = '';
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
    status.textContent = '等待分析';
    roi = null;
    overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
  }
  source.addEventListener('change', chooseVideo);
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
      currentCycleText = cycleIndex >= 0
        ? `原影片第 ${cycleIndex + (analysis.first_cycle_number || 2)} 圈`
        : '週期間隔';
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
    perCycle.forEach((c, i) => {
      const bar = document.createElement('div');
      bar.className = 'video-depth-bar';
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
    narrative.textContent = `每圈最大膝彎曲角度平均 ${mean.toFixed(2)}°，圈間標準差 ${variability.toFixed(2)}°，表示踩踏深度${stability}。長條以 0° 為起點，上限為 ${scaleMax}°。`;
    postureTarget.append(narrative);
  }

  function renderEmgSummary() {
    emgTarget.replaceChildren();
    const cycles = analysis.cycles || [];
    const streams = analysis.emg_series || [];
    const emgZero = Number(anchor.value);
    const heading = document.createElement('div');
    heading.className = 'video-analysis-section-head';
    heading.innerHTML = '<h4>肌肉表現</h4><p>依保留影片的踩踏週期計算；原影片第 1 圈不納入。</p>';
    emgTarget.append(heading);
    if (!cycles.length || !streams.length) {
      const note = document.createElement('p');
      note.className = 'video-summary-empty';
      note.textContent = '這段影片沒有可對齊的肌電資料。';
      emgTarget.append(note);
      return;
    }
    if (!anchor.value.trim() || !Number.isFinite(emgZero) || emgZero < 0) {
      const note = document.createElement('p');
      note.className = 'video-summary-empty';
      note.textContent = '請先確認保留影片起點對應的肌電時間。';
      emgTarget.append(note);
      return;
    }
    const grid = document.createElement('div');
    grid.className = 'video-muscle-grid';
    const muscles = streams.map(stream => {
      const perCycle = cycles.map(([start, end]) => {
        const emgStart = emgZero + start, emgEnd = emgZero + end;
        const values = stream.data.filter(([t]) => emgStart <= t && t < emgEnd).map(([, rms]) => rms);
        return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
      });
      const allRms = cycles.flatMap(([start, end]) => {
        const emgStart = emgZero + start, emgEnd = emgZero + end;
        return stream.data.filter(([t]) => emgStart <= t && t < emgEnd).map(([, rms]) => rms);
      });
      const mean = allRms.length ? allRms.reduce((a, b) => a + b, 0) / allRms.length : null;
      const peak = allRms.length ? allRms.reduce((hi, v) => Math.max(hi, v), -Infinity) : null;
      return {name: stream.name, mean, peak, first: perCycle[0], last: perCycle[perCycle.length - 1]};
    });
    muscles.forEach(muscle => {
      const card = document.createElement('div');
      card.className = 'video-muscle-card';
      const title = document.createElement('h5');
      title.textContent = muscle.name;
      const numbers = document.createElement('div');
      numbers.className = 'video-muscle-numbers';
      const average = document.createElement('span');
      average.textContent = `平均肌電振幅 ${muscle.mean == null ? '—' : muscle.mean.toFixed(3)} mV`;
      const peak = document.createElement('span');
      peak.textContent = `最高肌電振幅 ${muscle.peak == null ? '—' : muscle.peak.toFixed(3)} mV`;
      numbers.append(average, peak);
      const change = muscle.first == null || muscle.last == null || muscle.first === 0
        ? null : (muscle.last - muscle.first) / muscle.first * 100;
      const trend = document.createElement('div');
      trend.className = `video-muscle-trend video-muscle-trend--${change == null ? 'flat' : change > 5 ? 'up' : change < -5 ? 'down' : 'flat'}`;
      trend.textContent = change == null ? '圈間資料不足' :
        change > 5 ? `肌電振幅上升（+${change.toFixed(0)}%）` :
        change < -5 ? `肌電振幅下降（${change.toFixed(0)}%）` :
        `肌電振幅大致穩定（${change >= 0 ? '+' : ''}${change.toFixed(0)}%）`;
      card.append(title, numbers, trend);
      grid.append(card);
    });
    emgTarget.append(grid);
  }

  button.addEventListener('click', async () => {
    if (!roi) { status.textContent = '請先在側面影片上框選病人'; return; }
    clearAnalysis();
    const currentRequest = requestId;
    button.disabled = true;
    status.textContent = '正在分析影片影格，請稍候…';
    try {
      const url = new URL(source.selectedOptions[0].dataset.analysisUrl, location.href);
      url.searchParams.set('side', panel.querySelector('.video-joint-side').value);
      Object.entries(roi).forEach(([key, value]) => url.searchParams.set(`roi_${key}`, value.toFixed(4)));
      const response = await fetch(url);
      const result = await response.json();
      if (currentRequest !== requestId) return;
      if (!response.ok) throw new Error(result.error || '影片分析失敗');
      analysis = result;
      player.pause();
      player.src = result.clip_url;
      player.load();
      const alignment = result.emg_alignment || {state: 'unavailable'};
      if (alignment.state === 'automatic') {
        anchor.value = alignment.anchor_s.toFixed(2);
        const offset = alignment.anchor_s - result.source_start_s;
        if (anchorHelp) anchorHelp.textContent = `已自動對齊：影片與肌電時間偏移 ${offset >= 0 ? '+' : ''}${offset.toFixed(2)} 秒。${alignment.reason} 比對 ${alignment.matched_cycles} 圈，平均踏頻誤差 ${alignment.cadence_error_rpm} 轉／分鐘。可在上方手動修正。`;
      } else {
        anchor.value = '';
        if (anchorHelp) anchorHelp.textContent = `${alignment.reason || '無法可靠自動對齊。'} 請輸入原影片第 2 圈起點在肌電資料中的秒數；原影片此處為 ${result.source_start_s.toFixed(2)} 秒，僅在兩者同時開始錄製時才可直接使用。`;
      }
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
      renderRideSummary(); renderPostureSummary(); renderEmgSummary(); drawOverlay();
      anchor.oninput = renderEmgSummary;
      status.textContent = `分析完成：已略過原影片第 1 圈，保留 ${result.cycles.length} 個完整圈、${result.sampled_frames} 個有效影格。`;
    } catch (error) {
      if (currentRequest === requestId) status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
});
