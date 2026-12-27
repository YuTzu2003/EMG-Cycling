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
  let tracks = {}, enabled = true;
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
    let low = 0, high = rows.length;
    while (low < high) { const mid = (low + high) >> 1; if (rows[mid][0] < time) low = mid + 1; else high = mid; }
    const at = low > 0 && time - rows[low - 1][0] < (rows[low]?.[0] ?? Infinity) - time ? low - 1 : low;
    if (!rows[at] || Math.abs(rows[at][0] - time) > .15) return;
    const scale = Math.min(video.clientWidth / video.videoWidth, video.clientHeight / video.videoHeight);
    const w = video.videoWidth * scale, h = video.videoHeight * scale;
    const x = video.offsetLeft + (video.clientWidth - w) / 2, y = video.offsetTop + (video.clientHeight - h) / 2;
    const points = rows[at][1].map(point => point ? [x + point[0] * w, y + point[1] * h] : null);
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
    setEnabled(value) { enabled = value; },
  };
  requestAnimationFrame(tick);
})();
