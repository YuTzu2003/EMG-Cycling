// 影片分析頁的同步播放：兩支影片、EMG、踩踏角度、踏板與身體位置共用 EMG 的時間。
// 播放時以主要影片（做過踩踏分析的側面影片）的時間為準，另一支影片跟著它。
(() => {
  const root = document.querySelector('.playback');
  if (!root) return;
  const $ = selector => root.querySelector(selector);
  if (!$('.playback-bar')) return;
  const canvas = $('.playback-tracks'), context = canvas.getContext('2d', { willReadFrequently: true });      // 用 CPU 繪圖，顯示晶片留給兩支影片
  const seekBar = $('.playback-seek'), offsetInput = $('#playback-offset'), state = $('.playback-align-state');
  const saveButton = $('.playback-save'), autoButton = $('.playback-auto'), playButton = $('.playback-play');
  const token = name => getComputedStyle(root).getPropertyValue(name).trim();
  const colors = { right: token('--sync-curve-red'), left: token('--sync-curve-teal'), power: token('--chart-power'),
    cadence: token('--chart-cadence'), body: window.EmgCharts.BODY_COLORS, playhead: token('--palette-343a40'), ink: token('--palette-343a40'), muted: token('--palette-6e6e73'),
    grid: token('--palette-e9ecef'), down: token('--palette-dfe7ed') };
  const REDRAW_MS = 40;      // 播放時每秒最多重畫 25 次；每格都畫會佔住顯示晶片，兩支影片會停頓
  const LABEL = 80, VALUE = 64, AXIS = 24, FRAME = 1 / 60;
  let data, players = [], clip = null, stability = {}, savedAnalysis = null, group = 'emg', lanes = [], time = 0, playing = false, rate = 1, span = 30, offset = 0;
  let last = performance.now(), drawn = 0, dirty = true, dragging = false, held = null, width = 600, height = 300;

  // 每支影片第 0 秒對應的 EMG 時間；調整對齊時兩支影片一起移動。
  const startOf = player => player.offset_s + offset - clip.offset_s + player.shift;
  const rightAngle = seconds => {
    const crank = clip?.crank;
    if (!crank) return null;
    const at = seconds - offset, index = firstAtOrAfter(crank.t, at);
    const near = index > 0 && at - crank.t[index - 1] < (crank.t[index] ?? Infinity) - at ? index - 1 : index;
    return Math.abs((crank.t[near] ?? Infinity) - at) < .1 ? crank.right[near] : null;
  };
  function firstAtOrAfter(times, value) {
    let low = 0, high = times.length;
    while (low < high) { const middle = (low + high) >> 1; if (times[middle] < value) low = middle + 1; else high = middle; }
    return low;
  }

  // ── 軌道 ──
  function buildLanes() {
    const bodyLanes = ['side', 'front'].flatMap(view => (stability[view]?.signals || [])
      .filter(signal => stability[view].series[signal.key])
      .map((signal, index) => {
        const points = stability[view].series[signal.key];
        return { type: 'body', label: signal.name, height: 48, color: colors.body[index], points, times: points.map(point => point[0]),
          limit: Math.max(...points.map(point => Math.abs(point[1] ?? 0)), 1e-6) * 1.05 };
      }));
    $('.playback-groups').hidden = !bodyLanes.length;
    const body = group === 'body' && bodyLanes.length > 0;
    root.querySelectorAll('.playback-legend').forEach(note => { note.hidden = (note.dataset.group === 'body') !== body; });
    $('.playback-muscles').hidden = body;
    const shown = new Set([...root.querySelectorAll('.playback-muscles input:checked')].map(input => input.value));
    lanes = body ? bodyLanes : data.channels.filter(channel => shown.has(channel.name))
      .map(channel => ({ ...channel, type: 'emg', height: 36, color: colors[channel.side] || colors.ink }));
    if (!body) for (const [key, label, unit, color] of [['power', '踏板功率', 'W', colors.power]]) {
      const values = data.pedal[key];
      const top = Math.max(...values.filter(Number.isFinite), 0);
      if (top > 0) lanes.push({ type: 'pedal', label, unit, color, values, top: top * 1.1, height: 48 });
    }
    resize();
  }
  function resize() {
    const ratio = window.devicePixelRatio || 1;
    width = canvas.parentElement.clientWidth - 2 * parseFloat(getComputedStyle(canvas.parentElement).paddingLeft);
    // 固定同一視窗內的圖表區高度，再依目前可見曲線數量平均分配；曲線多時保留可讀的最小高度。
    const videoGrid = $('.playback-video-column .video-grid');
    const panel = $('.playback-signals');
    const desktop = window.matchMedia('(min-width: 901px)').matches;
    const style = getComputedStyle(panel);
    const panelExtras = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
      + [...panel.children].filter(node => node !== canvas && !node.hidden).reduce((sum, node) => {
        const css = getComputedStyle(node);
        return sum + node.offsetHeight + parseFloat(css.marginTop) + parseFloat(css.marginBottom);
      }, 0);
    const available = desktop && videoGrid.offsetHeight
      ? Math.max(120, videoGrid.offsetHeight - panelExtras - AXIS)
      : Math.max(240, Math.min(640, Math.round(window.innerHeight * .48)));
    const laneHeight = lanes.length ? Math.max(30, available / lanes.length) : 0;
    lanes.forEach(lane => { lane.height = laneHeight; });
    height = Math.max(available, laneHeight * lanes.length) + AXIS;
    canvas.style.height = `${height}px`;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    dirty = true;
  }

  // ── 繪圖 ──
  function visible() {
    if (held) return held;
    if (!span || span >= data.duration_s) return [0, data.duration_s];
    const start = Math.min(Math.max(time - span / 2, 0), data.duration_s - span);
    return [start, start + span];
  }
  const plotWidth = () => Math.max(50, width - LABEL - VALUE);
  const xOf = (seconds, view) => LABEL + (seconds - view[0]) / (view[1] - view[0]) * plotWidth();
  const secondsAt = (x, view) => view[0] + (x - LABEL) / plotWidth() * (view[1] - view[0]);

  function line(points, color) {
    context.beginPath();
    let pen = false;
    for (const point of points) {
      if (!point) { pen = false; continue; }
      if (pen) context.lineTo(...point); else context.moveTo(...point);
      pen = true;
    }
    context.strokeStyle = color; context.lineWidth = 1.7;
    context.lineJoin = 'round'; context.lineCap = 'round'; context.stroke();
  }
  function shadeDownstroke(side, top, bottom, view) {
    const crank = clip?.crank;
    if (!crank || !side) return;
    context.fillStyle = colors.down;
    const turn = side === 'right' ? 0 : 180;
    const begin = Math.max(0, firstAtOrAfter(crank.t, view[0] - offset) - 1);
    const end = Math.min(crank.t.length, firstAtOrAfter(crank.t, view[1] - offset) + 1);
    let from = null;
    for (let i = begin; i <= end; i++) {
      const down = i < end && (crank.right[i] + turn) % 360 < 180;
      const gap = i > begin && i < end && crank.t[i] - crank.t[i - 1] > .3;
      if (from !== null && (!down || gap)) {
        const until = xOf(crank.t[Math.min(gap ? i - 1 : i, end - 1)] + offset, view);
        context.fillRect(from, top, until - from, bottom - top);
        from = null;
      }
      if (down && from === null) from = xOf(crank.t[i] + offset, view);
    }
  }
  function drawEmg(lane, top, bottom, view) {
    shadeDownstroke(lane.side, top, bottom, view);
    const { values } = lane, step = data.step_s, limit = lane.scale || 1e-6;
    const begin = Math.max(0, Math.floor(view[0] / step)), end = Math.min(values.length - 1, Math.ceil(view[1] / step));
    const stride = Math.max(1, Math.floor((end - begin) / (plotWidth() * 1.5)));
    const points = [];
    for (let i = begin; i <= end; i += stride) {
      let peak = 0;      // 縮小顯示時取區間最大值，短暫的尖峰才不會消失
      for (let k = i; k < Math.min(i + stride, values.length); k++) peak = Math.max(peak, values[k]);
      points.push([xOf(i * step, view), bottom - 2 - Math.min(1, peak / limit) * (bottom - top - 5)]);
    }
    line(points, lane.color);
    const now = values[Math.round(time / step)];
    return now == null ? '' : `${now.toFixed(3)} mV`;
  }
  function drawAngle(top, bottom, view) {
    const crank = clip.crank;
    const y = degrees => bottom - 4 - degrees / 360 * (bottom - top - 8);
    const begin = Math.max(0, firstAtOrAfter(crank.t, view[0] - offset) - 1);
    const end = Math.min(crank.t.length, firstAtOrAfter(crank.t, view[1] - offset) + 1);
    const stride = Math.max(1, Math.floor((end - begin) / (plotWidth() * 1.5)));
    for (const [side, turn] of [['left', 180], ['right', 0]]) {
      const points = [];
      let before = null;
      for (let i = begin; i < end; i += stride) {
        const degrees = (crank.right[i] + turn) % 360;
        if (before !== null && Math.abs(degrees - before) > 180) points.push(null);
        points.push([xOf(crank.t[i] + offset, view), y(degrees)]);
        before = degrees;
      }
      line(points, colors[side]);
    }
    const now = rightAngle(time);
    return now == null ? '' : `右 ${Math.round(now) % 360}°`;
  }
  // 身體位置的時間從分析起點起算；中線是平均位置。
  function drawBody(lane, top, bottom, view) {
    const from = clip.clip_start_s + offset, middle = (top + bottom) / 2;
    const y = value => middle - value / lane.limit * (bottom - top - 6) / 2;
    const begin = Math.max(0, firstAtOrAfter(lane.times, view[0] - from) - 1);
    const end = Math.min(lane.times.length, firstAtOrAfter(lane.times, view[1] - from) + 1);
    context.fillStyle = colors.grid; context.fillRect(LABEL, middle, plotWidth(), 1);
    line(lane.points.slice(begin, end).map(([at, value]) => value == null ? null : [xOf(at + from, view), y(value)]), lane.color);
    const near = lane.points[firstAtOrAfter(lane.times, time - from)];
    return !near || near[1] == null || near[0] - (time - from) > .2 ? '' : `${near[1] >= 0 ? '+' : '−'}${Math.abs(near[1]).toFixed(1)}%`;
  }
  function drawPedal(lane, top, bottom, view) {
    const { t } = data.pedal;
    const points = t.map((seconds, i) => seconds < view[0] - 3 || seconds > view[1] + 3 || !Number.isFinite(lane.values[i]) ? null
      : [xOf(seconds, view), bottom - 3 - lane.values[i] / lane.top * (bottom - top - 6)]);
    let segment = [];
    const fillSegment = () => {
      if (!segment.length) return;
      context.beginPath();
      context.moveTo(segment[0][0], bottom - 3);
      for (const point of segment) context.lineTo(...point);
      context.lineTo(segment[segment.length - 1][0], bottom - 3);
      context.closePath();
      context.globalAlpha = .22;
      context.fillStyle = lane.color;
      context.fill();
      context.globalAlpha = 1;
      segment = [];
    };
    for (const point of points) {
      if (point) segment.push(point); else fillSegment();
    }
    fillSegment();
    line(points, lane.color);
    const next = firstAtOrAfter(t, time), value = lane.values[Math.max(0, next - (t[next] === time ? 0 : 1))];
    return Number.isFinite(value) && time >= t[0] ? `${Math.round(value)} ${lane.unit}` : '';
  }
  function draw() {
    const view = visible(), ratio = window.devicePixelRatio || 1, right = LABEL + plotWidth();
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    context.font = '13px system-ui, "Noto Sans TC", "Microsoft JhengHei", sans-serif';
    context.textBaseline = 'middle';
    const totalHeight = lanes.reduce((sum, lane) => sum + lane.height, 0);
    const length = view[1] - view[0], tick = [.5, 1, 2, 5, 10, 20, 30, 60].find(step => length / step <= plotWidth() / 45) || 120;
    context.fillStyle = 'rgba(111, 124, 138, .10)';
    for (let mark = Math.ceil(view[0] / tick) * tick; mark <= view[1] + 1e-6; mark += tick) {
      context.fillRect(Math.round(xOf(mark, view)), 0, 1, totalHeight);
    }
    let top = 0;
    for (const lane of lanes) {
      const bottom = top + lane.height;
      context.save();
      context.beginPath(); context.rect(LABEL, top, plotWidth(), lane.height); context.clip();
      const reading = lane.type === 'emg' ? drawEmg(lane, top, bottom, view)
        : lane.type === 'angle' ? drawAngle(top, bottom, view)
        : lane.type === 'body' ? drawBody(lane, top, bottom, view) : drawPedal(lane, top, bottom, view);
      context.restore();
      context.fillStyle = colors.ink; context.textAlign = 'left';
      context.fillText(lane.label, 0, (top + bottom) / 2, LABEL - 8);
      context.textAlign = 'right';
      context.fillText(reading, width, (top + bottom) / 2, VALUE - 6);
      context.fillStyle = colors.grid; context.fillRect(0, bottom - 1, width, 1);
      top = bottom;
    }
    context.fillStyle = colors.muted; context.textAlign = 'center';
    for (let mark = Math.ceil(view[0] / tick) * tick; mark <= view[1] + 1e-6; mark += tick) {
      const x = xOf(mark, view);
      if (x < right - 8) context.fillText(tick < 1 ? mark.toFixed(1) : `${Math.round(mark)}`, x, top + 13);
    }
    context.textAlign = 'left'; context.fillText('秒', right + 6, top + 13);
    context.fillStyle = colors.playhead; context.fillRect(xOf(time, view) - .75, 0, 1.5, top);

    $('.playback-clock').textContent = time.toFixed(2);
    seekBar.value = time;
    const progress = data.duration_s > 0 ? Math.min(100, Math.max(0, time / data.duration_s * 100)) : 0;
    seekBar.style.setProperty('--playback-progress', `${progress}%`);
    for (const player of players) {
      const { video, outside } = player, position = time - startOf(player);
      const message = broken(video) ? '瀏覽器無法播放這支影片' : position < -.02 ? `影片在 ${(-position).toFixed(1)} 秒後開始`
        : video.duration && position > video.duration + .02 ? '影片已結束' : '';
      outside.hidden = !message;
      outside.textContent = message;
    }
  }

  const broken = video => video.error || video.networkState === HTMLMediaElement.NETWORK_NO_SOURCE;
  const inside = (video, position) => position >= 0 && position < video.duration - .03;
  function moveVideos() {
    for (const player of players) {
      const { video } = player;
      if (video.readyState < 1) continue;
      const target = Math.min(Math.max(time - startOf(player), 0), Math.max(0, video.duration - .001));
      if (Math.abs(video.currentTime - target) > .001) video.currentTime = target;
    }
  }
  function seek(seconds) {
    time = Math.min(data.duration_s, Math.max(0, seconds));
    moveVideos();
    dirty = true;
  }
  const pauseVideos = () => players.forEach(({ video }) => video.pause());
  function setPlaying(value) {
    playing = value;
    if (!value) { pauseVideos(); moveVideos(); }
    else if (time >= data.duration_s - .02) seek(0);
    const label = value ? '暫停' : '播放';
    playButton.setAttribute('aria-label', label);
    playButton.title = label;
    playButton.querySelector('i').className = `bi ${value ? 'bi-pause-fill' : 'bi-play-fill'}`;
    last = performance.now();
  }
  function start(video, position) {
    if (Math.abs(video.currentTime - position) > .02) video.currentTime = position;
    video.playbackRate = rate;
    video.play().catch(() => {});
  }
  // 另一支影片：小誤差用微調速度追上，差太多才跳過去；主要影片停住時一起停。
  function follow(player, waiting) {
    const { video } = player, position = time - startOf(player);
    if (broken(video) || video.readyState < 1) return;
    if (waiting || !inside(video, position)) { if (!video.paused) video.pause(); return; }
    if (video.paused) { start(video, position); return; }
    if (video.seeking) return;
    const behind = position - video.currentTime;
    if (Math.abs(behind) > .3) { video.currentTime = position; return; }
    const speed = rate * (1 + Math.round(Math.min(.16, Math.max(-.16, behind * 2)) * 50) / 50);
    if (Math.abs(video.playbackRate - speed) > .001) video.playbackRate = speed;
  }
  function tick(now) {
    const elapsed = (now - last) / 1000 * rate;
    last = now;
    if (playing && !dragging) {
      const { video } = clip, position = time - startOf(clip);
      let waiting = false;
      if (!broken(video) && (video.readyState < 1 || inside(video, position))) {
        // 影片範圍內只跟著影片的時間；影片還在載入時訊號也停在原地
        waiting = video.paused || video.seeking || video.readyState < 2;
        if (!waiting) time = video.currentTime + startOf(clip);
        else if (video.paused && video.readyState >= 1) start(video, position);
      } else {
        time += elapsed;
        if (!video.paused) video.pause();
      }
      players.forEach(player => { if (player !== clip) follow(player, waiting); });
      if (time >= data.duration_s) { time = data.duration_s; setPlaying(false); }
      dirty = true;
    }
    if (dirty && (!playing || now - drawn >= REDRAW_MS)) { dirty = false; drawn = now; draw(); }
    requestAnimationFrame(tick);
  }

  // ── 對齊 ──
  function describeAlignment() {
    const error = clip.uncertainty_s && !clip.manual ? `，誤差約 ±${clip.uncertainty_s} 秒` : '';
    state.textContent = Math.abs(offset - clip.offset_s) > .0005 ? '已調整，尚未儲存'
      : clip.manual ? '使用手動設定的時間' : clip.aligned ? `自動對齊${error}` : '尚未對齊，以攝影機平常的開始時間播放';
    if (!clip.can_save) state.textContent += '（儲存前需先分析影片）';
    const other = players.find(player => player !== clip);
    if (clip.aligned && other && !other.aligned) state.textContent += `；${other.label}尚未對齊`;
    saveButton.disabled = !clip.can_save || Math.abs(offset - clip.offset_s) <= .0005;
    autoButton.disabled = !clip.can_save || !clip.manual;
  }
  function setOffset(value, fromInput = false) {
    if (!Number.isFinite(value)) return;
    offset = value;
    if (!fromInput) offsetInput.value = offset.toFixed(3);
    moveVideos();
    describeAlignment();
    dirty = true;
  }
  async function request(url, options) {
    const response = await fetch(url, { cache: 'no-store', ...options });
    if (response.redirected || response.status === 401) throw new Error('登入已過期，請重新登入。');
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload) throw new Error(payload?.error || `伺服器沒有回應（${response.status}）。`);
    return payload;
  }
  async function saveAlignment(anchor) {
    const controls = [saveButton, autoButton, offsetInput, ...root.querySelectorAll('[data-shift]')];
    controls.forEach(control => { control.disabled = true; });
    state.textContent = '正在儲存並重新計算…';
    const body = new FormData();
    body.append('csrf', root.dataset.csrf);
    if (anchor !== null) body.append('anchor_s', anchor);
    let failure = null;
    try {
      let job = await request(clip.align_url, { method: 'POST', body });
      while (job.state !== 'done' && job.state !== 'error') {
        await new Promise(resolve => setTimeout(resolve, 1000));
        job = { ...job, ...await request(job.status_url) };
      }
      if (job.state === 'error') throw new Error(job.error || '重新計算失敗。');
      await load();
    } catch (error) {
      failure = error.message;
    }
    controls.forEach(control => { control.disabled = false; });
    describeAlignment();
    if (failure) state.textContent = failure;
    else window.dispatchEvent(new Event('video-alignment-saved'));
  }

  // 完成的骨架影片從分析起點開始，將裁切時間加回同步時間軸。
  function useAnalyzedVideo() {
    if (!savedAnalysis?.overlay?.slot || !savedAnalysis.skeleton_url) return;
    const player = players.find(item => item.kind === savedAnalysis.overlay.slot);
    if (!player) return;
    player.shift = Number(savedAnalysis.skeleton_start_s) || 0;
    clip = player;
    if (player.video.getAttribute('src') !== savedAnalysis.skeleton_url) {
      player.video.src = savedAnalysis.skeleton_url;
      player.video.load();
    }
    const front = players.find(item => item.kind === savedAnalysis.front_skeleton_slot);
    if (front && savedAnalysis.front_skeleton_url && front.video.getAttribute('src') !== savedAnalysis.front_skeleton_url) {
      front.shift = 0;
      front.video.src = savedAnalysis.front_skeleton_url;
      front.video.load();
    }
    dirty = true;
  }

  async function load() {
    data = await request(root.dataset.url);
    if (!data.videos.length) throw new Error('沒有可播放的影片。');
    players = data.videos.map(item => {
      const card = $(`[data-video-slot="${item.kind}"]`);
      const video = card.querySelector('video');
      if (video.getAttribute('src') !== item.url) {
        video.src = item.url;
        video.load();
      }
      return { ...item, shift: Number(item.shift) || 0,
        video, outside: card.querySelector('.playback-outside') };
    });
    clip = players.find(player => player.kind === savedAnalysis?.overlay?.slot)
      || players.find(player => player.primary) || players.find(player => player.crank) || players[0];
    useAnalyzedVideo();
    seekBar.max = data.duration_s;
    setOffset(clip.offset_s);
    buildLanes();
  }

  // ── 操作 ──
  playButton.addEventListener('click', () => setPlaying(!playing));
  root.querySelectorAll('[data-step]').forEach(button => button.addEventListener('click', () => {
    setPlaying(false); seek(time + button.dataset.step * FRAME);
  }));
  root.querySelectorAll('[data-shift]').forEach(button => button.addEventListener('click', () => {
    setPlaying(false); setOffset(Math.round((offset + Number(button.dataset.shift)) * 1000) / 1000);
  }));
  seekBar.addEventListener('input', () => seek(Number(seekBar.value)));
  offsetInput.addEventListener('input', () => { if (offsetInput.value !== '') setOffset(Number(offsetInput.value), true); });
  root.querySelectorAll('.playback-rate').forEach(button => button.addEventListener('click', () => {
    rate = Number(button.dataset.rate);
    root.querySelectorAll('.playback-rate').forEach(option => {
      const selected = option === button;
      option.classList.toggle('active', selected);
      option.setAttribute('aria-pressed', String(selected));
    });
    const speed = $('.playback-speed-button');
    speed.setAttribute('aria-label', `播放速度：${rate} 倍`);
    players.forEach(({ video }) => { video.playbackRate = rate; });
  }));
  $('.playback-window').addEventListener('change', event => { span = Number(event.target.value); dirty = true; });
  $('.playback-groups').addEventListener('change', event => { group = event.target.value; buildLanes(); });
  $('.playback-muscles').addEventListener('change', buildLanes);
  saveButton.addEventListener('click', () => saveAlignment((offset + clip.clip_start_s).toFixed(4)));
  autoButton.addEventListener('click', () => saveAlignment(null));
  root.addEventListener('keydown', event => {
    if (!data || event.target.closest('input:not(.playback-seek), select, summary')) return;
    if (event.code === 'Space' && !event.target.closest('button, label')) { event.preventDefault(); setPlaying(!playing); }
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault(); setPlaying(false);
      seek(time + (event.key === 'ArrowLeft' ? -1 : 1) * (event.shiftKey ? 1 : FRAME));
    }
  });
  const pointerSeconds = event => secondsAt(Math.min(Math.max(event.offsetX, LABEL), LABEL + plotWidth()), held || visible());
  canvas.addEventListener('pointerdown', event => {
    if (!data || event.offsetX < LABEL || event.offsetX > LABEL + plotWidth()) return;
    held = visible(); dragging = true; pauseVideos(); canvas.setPointerCapture(event.pointerId); seek(pointerSeconds(event));
  });
  canvas.addEventListener('pointermove', event => { if (dragging) seek(pointerSeconds(event)); });
  for (const name of ['pointerup', 'pointercancel']) canvas.addEventListener(name, () => { dragging = false; held = null; last = performance.now(); dirty = true; });

  // 影片分析的結果：穩定度曲線、骨架影片，以及從分析圖表跳到同一個時間。
  window.VideoSync = {
    async show(result, reanalyzed) {
      stability = result.stability || {};
      savedAnalysis = result;
      if (!data) return;
      setPlaying(false);
      if (reanalyzed) {
        try { await load(); } catch (error) { state.textContent = error.message; return; }
      }
      useAnalyzedVideo();
      buildLanes();
    },
    seek(clipTime, body = false) {
      if (!data || !Number.isFinite(clipTime)) return;
      setPlaying(false);
      seek(clipTime + clip.clip_start_s + offset);
      if (!body) return;
      $('#playback-group-body').checked = true;
      group = 'body';
      buildLanes();
      root.scrollIntoView({ block: 'start', behavior: 'smooth' });
    },
  };
  load().then(() => {
    for (const channel of data.channels) {
      const label = document.createElement('label'), input = document.createElement('input');
      input.type = 'checkbox'; input.name = 'muscle'; input.value = channel.name; input.checked = true;
      label.append(input, channel.label);
      $('.playback-muscles').append(label);
    }
    // 兩支影片由共用控制列操作，播放時保持靜音。
    for (const { video } of players) {
      video.controls = false;
      video.muted = true;
      video.addEventListener('loadedmetadata', () => {
        if (video.videoWidth && video.videoHeight)
          video.parentElement.style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`;
        moveVideos();
      });
      if (video.readyState >= 1 && video.videoWidth && video.videoHeight)
        video.parentElement.style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`;
      video.addEventListener('click', () => setPlaying(!playing));
      for (const name of ['loadedmetadata', 'seeked', 'error']) video.addEventListener(name, () => { dirty = true; });
    }
    $('.playback-message').hidden = true;
    $('.playback-bar').hidden = $('.playback-signals').hidden = false;
    useAnalyzedVideo();
    moveVideos();
    buildLanes();
    new ResizeObserver(resize).observe(canvas.parentElement);
    new ResizeObserver(resize).observe($('.playback-video-column .video-grid'));
    window.addEventListener('resize', resize);
    requestAnimationFrame(tick);
  }).catch(error => { data = undefined; $('.playback-message').textContent = error.message; });
})();
