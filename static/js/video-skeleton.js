// 在原影片疊加已辨識的關節，兩個視角共用同一個顯示狀態與播放時間。
(() => {
  const root = document.querySelector('.playback');
  if (!root) return;
  const links = [[5, 6], [5, 7], [7, 9], [6, 8], [8, 10], [5, 11], [6, 12],
    [11, 12], [11, 13], [13, 15], [12, 14], [14, 16]];
  const layers = [...root.querySelectorAll('.video-card video')].map(video => {
    const canvas = document.createElement('canvas');
    canvas.className = 'video-skeleton-overlay';
    canvas.setAttribute('aria-hidden', 'true');
    video.parentElement.append(canvas);
    return { video, canvas, context: canvas.getContext('2d'), kind: video.closest('[data-video-slot]').dataset.videoSlot };
  });
  let tracks = {}, enabled = true, analysis = null;
  function nearest(rows, time) {
    if (!rows?.length) return null;
    let low = 0, high = rows.length;
    while (low < high) { const mid = (low + high) >> 1; if (rows[mid][0] < time) low = mid + 1; else high = mid; }
    const index = low > 0 && time - rows[low - 1][0] < (rows[low]?.[0] ?? Infinity) - time ? low - 1 : low;
    return rows[index] && Math.abs(rows[index][0] - time) <= .15 ? rows[index] : null;
  }
  function draw(layer) {
    const { video, canvas, context, kind } = layer;
    const width = canvas.clientWidth, height = canvas.clientHeight, ratio = window.devicePixelRatio || 1;
    if (!width || !height) return;
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    const rows = tracks[kind]?.rows;
    if (!enabled || !rows?.length || video.readyState < 2 || !video.videoWidth) return;
    const time = video.currentTime;
    const row = nearest(rows, time);
    if (!row) return;
    const scale = Math.min(video.clientWidth / video.videoWidth, video.clientHeight / video.videoHeight);
    const w = video.videoWidth * scale, h = video.videoHeight * scale;
    const x = video.offsetLeft + (video.clientWidth - w) / 2, y = video.offsetTop + (video.clientHeight - h) / 2;
    const points = row[1].map(point => point ? [x + point[0] * w, y + point[1] * h] : null);
    context.strokeStyle = '#5ae678'; context.fillStyle = '#5ae678';
    context.lineWidth = Math.max(2, h / 240); context.lineJoin = 'round';
    context.shadowColor = 'rgba(0,0,0,.7)'; context.shadowBlur = 2;
    for (const [a, b] of links) {
      if (!points[a] || !points[b]) continue;
      context.beginPath(); context.moveTo(...points[a]); context.lineTo(...points[b]); context.stroke();
    }
    for (const point of points.filter(Boolean)) {
      context.beginPath(); context.arc(...point, Math.max(3, h / 150), 0, 2 * Math.PI); context.fill();
    }
    if (analysis?.slot !== kind) return;
    const relative = time - analysis.source_start_s;
    const cycle = analysis.cycles.findIndex(([start, end]) => relative >= start && relative < end);
    if (relative < 0 || relative > (analysis.cycles.at(-1)?.[1] ?? 0)) return;
    const resultRow = nearest(analysis.rows, relative);
    const knee = resultRow?.[1];
    const crankAngle = resultRow?.[2];
    const lines = [cycle < 0 ? 'Cycle: Between cycles' : `Cycle: ${cycle + analysis.first_cycle_number}`];
    lines.push(Number.isFinite(knee) ? `Knee flexion: ${(180 - knee).toFixed(1)}°` : 'Knee flexion: --');
    if (Number.isFinite(crankAngle)) lines.push(`Crank angle: ${Math.round(crankAngle) % 360}°`);
    context.shadowBlur = 0;
    const font = Math.max(12, Math.min(18, h * .031));
    context.font = `${font}px sans-serif`;
    const boxWidth = Math.min(w - 16, Math.max(...lines.map(line => context.measureText(line).width)) + 8);
    const hudX = x + w - boxWidth - 10;
    context.textBaseline = 'top'; context.lineWidth = 2; context.strokeStyle = '#000';
    lines.forEach((line, index) => {
      const hudY = y + 10 + index * (font + 7);
      context.fillStyle = 'rgba(15,23,40,.3)'; context.fillRect(hudX, hudY - 2, boxWidth, font + 4);
      context.strokeText(line, hudX + 4, hudY, boxWidth - 8);
      context.fillStyle = '#fff'; context.fillText(line, hudX + 4, hudY, boxWidth - 8);
    });
    const ankle = points[analysis.side === 'L' ? 15 : 16];
    if (ankle && Number.isFinite(crankAngle)) {
      const radius = Math.max(14, Math.min(28, h * .031));
      const text = `${Math.round(crankAngle) % 360}°`;
      const pad = 6;
      context.font = `${Math.max(11, font * .65)}px sans-serif`;
      const panelWidth = radius * 2 + pad * 3 + context.measureText(text).width;
      const panelHeight = radius * 2 + pad * 2;
      let panelX = ankle[0] + 14, panelY = ankle[1] - panelHeight - 10;
      if (panelX + panelWidth > x + w - 4) panelX = ankle[0] - 14 - panelWidth;
      if (panelY < y + 4) panelY = ankle[1] + 10;
      panelX = Math.max(x + 4, Math.min(panelX, x + w - panelWidth - 4));
      panelY = Math.max(y + 4, Math.min(panelY, y + h - panelHeight - 4));
      const cx = panelX + pad + radius, cy = panelY + panelHeight / 2;
      context.fillStyle = 'rgba(15,23,40,.65)'; context.fillRect(panelX, panelY, panelWidth, panelHeight);
      const angle = (crankAngle - 90) * Math.PI / 180;
      context.strokeStyle = 'rgba(255,255,255,.85)'; context.lineWidth = 2;
      context.beginPath(); context.arc(cx, cy, radius, 0, Math.PI * 2); context.stroke();
      context.strokeStyle = '#ffd100'; context.beginPath(); context.moveTo(cx, cy);
      context.lineTo(cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)); context.stroke();
      context.fillStyle = '#fff'; context.textBaseline = 'middle'; context.fillText(text, cx + radius + pad, cy);
    }
  }
  // 只在影片時間、尺寸或顯示狀態改變時重畫，暫停時不持續占用繪圖資源。
  let drawn = 0;
  function tick(now) {
    if (now - drawn < 40) { requestAnimationFrame(tick); return; }
    drawn = now;
    for (const layer of layers) {
      const key = `${layer.video.currentTime}:${layer.video.readyState}:${layer.canvas.clientWidth}:${layer.canvas.clientHeight}:${enabled}`;
      if (layer.key !== key) { layer.key = key; draw(layer); }
    }
    requestAnimationFrame(tick);
  }
  window.VideoSkeleton = {
    setTracks(value) { tracks = value || {}; layers.forEach(layer => { layer.key = null; }); },
    setAnalysis(value) {
      analysis = value || null;
      layers.forEach(layer => { layer.key = null; });
    },
    setEnabled(value) { enabled = value; },
  };
  requestAnimationFrame(tick);
})();
