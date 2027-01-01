// Synchronised viewer: one clock T (seconds since EMG sample 0) drives the video,
// the progress bar and every signal track.
//   video.currentTime = T - videoOffset        resistance time = file time + resOffset
(async function () {
  const meta = await api(`/api/records/${KEY}/meta`);
  const [env, res, crk] = await Promise.all([
    meta.channels.length ? api(`/api/records/${KEY}/envelope`) : null,
    meta.has_resistance ? api(`/api/records/${KEY}/resistance`) : null,
    meta.has_crank ? api(`/api/records/${KEY}/crank`) : null]);
  const D = Math.max(meta.duration_s || 0, 0.001);
  const INK = '#0b0b0b', INK2 = '#52514e', MUTED = '#898781', GRID = '#e1e0d9', AXIS = '#c3c2b7', C1 = PALETTE[0], C2 = PALETTE[1];

  // ---------------------------------------------------------------- state
  let T = 0, playing = false, rate = 1, win = 10, mode = 'env', lastTick = performance.now(), dirty = true;
  let vOff = meta.video_offset_s, rOff = meta.res_offset_s, frozen = null, hoverT = null;
  let vLag = 0;                                   // the camera on screen started this long after the main camera
  const VO = () => vOff + vLag;                   // where the video on screen starts on the record's clock
  let raw = null, rawPending = false;
  const video = meta.video ? document.createElement('video') : null;
  let vDur = meta.video ? (meta.video.duration_s || 0) : 0;
  const fps = (meta.video && meta.video.fps) || 30;

  // ---------------------------------------------------------------- video
  if (video) {
    video.src = meta.video.url; video.preload = 'auto'; video.playsInline = true; video.muted = true;
    $('#novideo').remove(); $('#vidbox').prepend(video);
    video.addEventListener('loadedmetadata', () => { if (!vDur || Math.abs(video.duration - vDur) > 0.05) vDur = video.duration; seek(T); });
    video.addEventListener('seeked', () => dirty = true);
    const vids = meta.videos || [];
    if (vids.length > 1) {                          // several cameras: choose which one to watch
      const sel = document.createElement('select'); sel.id = 'view'; sel.title = 'Camera';
      sel.innerHTML = vids.map((v, i) => `<option value="${i}">${v.label}</option>`).join('');
      const lab = document.createElement('label'); lab.htmlFor = 'view'; lab.textContent = 'Camera'; lab.style.margin = '0 0 0 12px';
      $('.transport').insertBefore(sel, $('.transport').querySelector('label[for=rate]'));
      $('.transport').insertBefore(lab, sel);
      sel.onchange = () => { const v = vids[+sel.value], was = playing; setPlaying(false);
        vLag = v.lag_s || 0; vDur = v.duration_s || 0; video.src = v.url; video.load(); if (was) setTimeout(() => setPlaying(true), 300); };
    }
    video.addEventListener('error', () => { $('#outside').style.display = 'flex';
      $('#outside').textContent = 'This browser cannot play the video file. Install ffmpeg and process the record again to get a browser-friendly copy.'; });
  } else { $('#novideo').textContent = 'This record has no video. The signals still play against the progress bar.'; $('#vOffBox').style.display = 'none'; }
  if (!res) $('#rOffBox').style.display = 'none';

  // ---------------------------------------------------------------- channels and lanes
  const chans = meta.channels.map((c, i) => ({...c, on: i < 8}));
  const envMax = {}, envMean = [];
  if (env) {
    for (const c of env.channels) { const s = c.rms.filter(v => v != null).sort((a, b) => a - b); envMax[c.channel] = (s[Math.floor(s.length * 0.995)] || 1e-6) * 1.2; }
    for (let i = 0; i < env.n; i++) { let a = 0, k = 0; for (const c of env.channels) if (c.rms[i] != null) { a += c.rms[i] / envMax[c.channel]; k++; } envMean.push(k ? a / k : 0); }
  }
  const envOf = ch => env.channels.find(c => c.channel === ch).rms;
  const RES_LANES = [
    {label: 'Torque', unit: 'N·m', keys: ['torque_left', 'torque_right'], names: ['left', 'right'], alt: ['torque_total']},
    {label: 'Crank angle', unit: '°', keys: ['angle_deg'], wrap: true, range: [0, 360]},
    {label: 'Cadence', unit: 'rpm', keys: ['cadence_rpm']},
    {label: 'Power', unit: 'W', keys: ['power_w']},
    {label: 'Resistance', unit: '', keys: ['resistance']}];
  let lanes = [];
  function buildLanes() {
    lanes = chans.filter(c => c.on).map(c => ({type: 'emg', ch: c.channel, label: c.name, h: 44}));
    if (crk && crk.t.length) lanes.push({type: 'res', src: crk, off: () => 0, label: 'Crank angle (video)', unit: '°',
      keys: ['right_deg', 'left_deg'], names: ['right', 'left'], lo: 0, hi: 360, wrap: true, h: 64});
    if (res) for (const L of RES_LANES) {
      let keys = L.keys.filter(k => res.cols[k]), names = L.names;
      if (!keys.length && L.alt) { keys = L.alt.filter(k => res.cols[k]); names = null; }
      if (!keys.length) continue;
      let lo = Infinity, hi = -Infinity;
      for (const k of keys) for (const v of res.cols[k]) if (v != null) { if (v < lo) lo = v; if (v > hi) hi = v; }
      if (L.range) [lo, hi] = L.range; else { if (lo > 0) lo = 0; const p = (hi - lo) * 0.08 || 1; hi += p; if (lo < 0) lo -= p; }
      lanes.push({type: 'res', src: res, off: () => rOff, label: L.label, unit: L.unit, keys, names: keys.length > 1 ? names : null, lo, hi, wrap: L.wrap, h: 58});
    }
    raw = null; resize();
  }
  $('#chans').innerHTML = chans.map(c => `<label><input type="checkbox" value="${c.channel}" ${c.on ? 'checked' : ''}> ${c.name}</label>`).join('');
  if (!chans.length) $('#chanCard').style.display = 'none';
  $('#chans').onchange = e => { chans.find(c => c.channel == e.target.value).on = e.target.checked; buildLanes(); };
  const setAll = on => { chans.forEach(c => c.on = on); $$('#chans input').forEach(i => i.checked = on); buildLanes(); };
  $('#chAll').onclick = () => setAll(true); $('#chNone').onclick = () => setAll(false);

  // ---------------------------------------------------------------- canvases
  const cv = $('#tracks'), ctx = cv.getContext('2d'), ov = $('#overview'), octx = ov.getContext('2d');
  const GL = 150, GR = 112, AX = 24;      // label gutter, value gutter, time axis
  let W = 800, H = 300, dpr = 1;
  function resize() {
    dpr = window.devicePixelRatio || 1; W = cv.parentElement.clientWidth - 32;
    H = lanes.reduce((a, l) => a + l.h, 0) + AX + 4;
    for (const [c, h] of [[cv, H], [ov, 46]]) { c.style.height = h + 'px'; c.width = Math.round(W * dpr); c.height = Math.round(h * dpr); }
    dirty = true;
  }
  window.addEventListener('resize', resize);
  const plotW = () => W - GL - GR;
  function view() {
    if (frozen) return frozen;
    if (!win || win >= D) return [0, D];
    const a = Math.min(Math.max(T - win / 2, 0), D - win); return [a, a + win];
  }
  const xOf = (t, v) => GL + (t - v[0]) / (v[1] - v[0]) * plotW();
  const tOf = (x, v) => v[0] + (x - GL) / plotW() * (v[1] - v[0]);

  // ---------------------------------------------------------------- raw EMG, fetched for the visible window only
  function wantRaw(v) {
    if (mode !== 'raw' || rawPending) return;
    const sel = chans.filter(c => c.on).map(c => c.channel); if (!sel.length) return;
    const span = v[1] - v[0], key = sel.join(',') + '|' + span.toFixed(3);
    const need1 = Math.min(D, v[1] + (playing ? 0.25 * span : 0));
    if (raw && raw.key === key && raw.a <= v[0] + 1e-6 && raw.b >= need1 - 1e-6) return;
    const a = Math.max(0, v[0] - 0.5 * span), b = Math.min(D, v[1] + 1.5 * span);
    rawPending = true;
    api(`/api/records/${KEY}/raw?t0=${a}&t1=${b}&px=${Math.round(plotW() * (b - a) / span)}&channels=${sel.join(',')}`)
      .then(r => { raw = {...r, key, a, b}; }).catch(() => {}).finally(() => { rawPending = false; dirty = true; });
  }

  // ---------------------------------------------------------------- drawing
  function resIndex(t, S, o) { // first index with S.t[i] + o >= t
    let lo = 0, hi = S.t.length; while (lo < hi) { const m = (lo + hi) >> 1; if (S.t[m] + o < t) lo = m + 1; else hi = m; } return lo;
  }
  function draw() {
    const v = view(), pw = plotW();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
    ctx.font = '12px "Segoe UI", system-ui, sans-serif'; ctx.textBaseline = 'middle';
    wantRaw(v);
    let y = 0;
    for (const L of lanes) {
      const top = y + 4, bot = y + L.h - 4, mid = (top + bot) / 2;
      ctx.fillStyle = INK; ctx.textAlign = 'left';
      let lab = T(L.label); const lab0 = lab; while (ctx.measureText(lab).width > GL - 14 && lab.length > 4) lab = lab.slice(0, -2); if (lab !== lab0) lab += '…';
      ctx.fillText(lab, 0, L.names ? mid - 8 : mid);
      ctx.save(); ctx.beginPath(); ctx.rect(GL, y, pw, L.h); ctx.clip();
      let read = '';
      if (L.type === 'emg') {
        const e = envOf(L.ch), mx = envMax[L.ch];
        const i0 = Math.max(0, Math.floor((v[0] - env.t0) / env.dt) - 1), i1 = Math.min(e.length - 1, Math.ceil((v[1] - env.t0) / env.dt) + 1);
        const rawOK = mode === 'raw' && raw && raw.channels[L.ch] && raw.a <= v[1] && raw.b >= v[0];
        if (mode === 'env' || !rawOK) {                      // RMS envelope: area from the baseline
          const k = mode === 'env' ? 1 : 0.5, base = mode === 'env' ? bot : mid, sc = (mode === 'env' ? (bot - top) : (bot - top) / 2) / mx;
          ctx.beginPath(); ctx.moveTo(xOf(env.t0 + i0 * env.dt, v), base);
          for (let i = i0; i <= i1; i++) ctx.lineTo(xOf(env.t0 + i * env.dt, v), base - Math.min(e[i] || 0, mx * 1.05) * sc * k);
          ctx.lineTo(xOf(env.t0 + i1 * env.dt, v), base); ctx.closePath();
          ctx.fillStyle = mode === 'env' ? 'rgba(42,120,214,.22)' : 'rgba(137,135,129,.2)'; ctx.fill();
          if (mode === 'env') { ctx.beginPath(); for (let i = i0; i <= i1; i++) { const X = xOf(env.t0 + i * env.dt, v), Y = base - Math.min(e[i] || 0, mx * 1.05) * sc; i === i0 ? ctx.moveTo(X, Y) : ctx.lineTo(X, Y); }
            ctx.strokeStyle = C1; ctx.lineWidth = 1.5; ctx.stroke(); }
        } else {                                             // raw signal around a centre line
          const d = raw.channels[L.ch], amp = mx * 3.4, sc = (bot - top) / 2 / amp, cl = val => mid - Math.max(-amp, Math.min(amp, val)) * sc;
          ctx.strokeStyle = GRID; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(GL, mid); ctx.lineTo(GL + pw, mid); ctx.stroke();
          ctx.strokeStyle = C1; ctx.lineWidth = 1; ctx.beginPath();
          if (raw.mode === 'raw') { let pen = false; for (let i = 0; i < d.length; i++) { const t = raw.t0 + i * raw.dt; if (t < v[0] - raw.dt || t > v[1] + raw.dt) continue;
              const X = xOf(t, v), Y = cl(d[i]); pen ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y); pen = true; } }
          else for (let i = 0; i < d.lo.length; i++) { if (d.lo[i] == null) continue; const t = raw.t0 + (i + 0.5) * raw.dt; if (t < v[0] || t > v[1]) continue;
              const X = xOf(t, v); ctx.moveTo(X, cl(d.lo[i])); ctx.lineTo(X, cl(d.hi[i]) - 0.5); }
          ctx.stroke();
        }
        const iT = Math.round((T - env.t0) / env.dt); if (e[iT] != null) read = e[iT].toFixed(4) + ' mV';
      } else {
        const sy = val => bot - (val - L.lo) / (L.hi - L.lo) * (bot - top);
        if (L.lo < 0 && L.hi > 0) { ctx.strokeStyle = GRID; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(GL, sy(0)); ctx.lineTo(GL + pw, sy(0)); ctx.stroke(); }
        const S = L.src, o = L.off();
        const a = Math.max(0, resIndex(v[0], S, o) - 1), b = Math.min(S.t.length - 1, resIndex(v[1], S, o) + 1), stride = Math.max(1, Math.floor((b - a) / (pw * 2)));
        L.keys.forEach((k, n) => { const col = S.cols[k]; ctx.strokeStyle = n ? C2 : C1; ctx.lineWidth = 1.6; ctx.lineJoin = 'round'; ctx.beginPath(); let pen = false, prev = null;
          for (let i = a; i <= b; i += stride) { const val = col[i]; if (val == null) { pen = false; continue; }
            if (L.wrap && prev != null && Math.abs(val - prev) > 180) pen = false;      // the angle jumps from 360 back to 0
            const X = xOf(S.t[i] + o, v), Y = sy(val); pen ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y); pen = true; prev = val; }
          ctx.stroke(); });
        const i = Math.min(S.t.length - 1, resIndex(T, S, o));
        if (T >= S.t[0] + o - 0.05 && T <= S.t[S.t.length - 1] + o + 0.05)
          read = L.keys.map(k => S.cols[k][i] == null ? '–' : S.cols[k][i].toFixed(L.unit === '°' ? 0 : 1)).join(' / ') + (L.unit ? ' ' + L.unit : '');
      }
      ctx.restore();
      if (L.names) { ctx.font = '11px "Segoe UI", system-ui, sans-serif'; let lx = 0;       // two-series lane: legend under its label
        L.names.forEach((nm, n) => { ctx.fillStyle = n ? C2 : C1; ctx.fillRect(lx, mid + 5, 9, 9); ctx.fillStyle = INK2; ctx.fillText(T(nm), lx + 13, mid + 10); lx += 22 + ctx.measureText(T(nm)).width; });
        ctx.font = '12px "Segoe UI", system-ui, sans-serif'; }
      ctx.fillStyle = INK2; ctx.textAlign = 'right'; ctx.font = '11.5px ui-monospace, Consolas, monospace'; ctx.fillText(read, W, mid); ctx.font = '12px "Segoe UI", system-ui, sans-serif';
      y += L.h; ctx.strokeStyle = GRID; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(0, y + .5); ctx.lineTo(W, y + .5); ctx.stroke();
    }
    // time axis
    ctx.strokeStyle = AXIS; ctx.beginPath(); ctx.moveTo(GL, y + .5); ctx.lineTo(GL + pw, y + .5); ctx.stroke();
    ctx.fillStyle = MUTED; ctx.textAlign = 'center'; ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    for (const t of Charts.ticks(v[0], v[1], Math.max(4, Math.floor(pw / 90)))) { if (t < v[0] || t > v[1]) continue; const X = xOf(t, v);
      ctx.beginPath(); ctx.moveTo(X, y); ctx.lineTo(X, y + 4); ctx.stroke(); ctx.fillText(Charts.num(t) + ' s', X, y + 14); }
    if (!lanes.length) { ctx.fillStyle = MUTED; ctx.textAlign = 'left'; ctx.fillText(T('Tick a channel below to show it.'), GL, 12); }
    if (hoverT != null && hoverT >= v[0] && hoverT <= v[1]) { ctx.strokeStyle = AXIS; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(xOf(hoverT, v), 0); ctx.lineTo(xOf(hoverT, v), y); ctx.stroke(); ctx.setLineDash([]); }
    // playhead
    const X = xOf(T, v); ctx.strokeStyle = INK; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.moveTo(X, 0); ctx.lineTo(X, y); ctx.stroke();
    ctx.fillStyle = INK; ctx.beginPath(); ctx.moveTo(X - 5, 0); ctx.lineTo(X + 5, 0); ctx.lineTo(X, 7); ctx.closePath(); ctx.fill();

    // overview of the whole record
    octx.setTransform(dpr, 0, 0, dpr, 0, 0); octx.clearRect(0, 0, W, 46);
    const ox = t => GL + t / D * pw;
    octx.fillStyle = '#f1f1ee'; octx.fillRect(GL, 2, pw, 40);
    if (envMean.length) { octx.beginPath(); octx.moveTo(ox(0), 42); const st = Math.max(1, Math.floor(envMean.length / pw));
      for (let i = 0; i < envMean.length; i += st) octx.lineTo(ox(env.t0 + i * env.dt), 42 - Math.min(1, envMean[i]) * 38);
      octx.lineTo(ox(D), 42); octx.closePath(); octx.fillStyle = 'rgba(42,120,214,.35)'; octx.fill(); }
    if (video && vDur) { octx.fillStyle = INK2; octx.fillRect(ox(Math.max(0, VO())), 43, Math.max(1, ox(Math.min(D, VO() + vDur)) - ox(Math.max(0, VO()))), 2); }
    if (v[1] - v[0] < D) { octx.strokeStyle = INK; octx.lineWidth = 1; octx.strokeRect(ox(v[0]) + .5, 2.5, ox(v[1]) - ox(v[0]) - 1, 39); }
    octx.strokeStyle = INK; octx.lineWidth = 1.5; octx.beginPath(); octx.moveTo(ox(T), 0); octx.lineTo(ox(T), 46); octx.stroke();
    octx.fillStyle = INK2; octx.font = '11.5px "Segoe UI", system-ui, sans-serif'; octx.textBaseline = 'middle'; octx.textAlign = 'left';
    octx.fillText(T('Whole record'), 0, 16); octx.fillStyle = MUTED; octx.fillText(video ? T('bar = video') : '', 0, 32);

    $('#clock').textContent = fmtTime(T) + ' / ' + fmtTime(D);
    if (document.activeElement !== seekEl || !seeking) seekEl.value = T;
    if (video) { const vt = T - VO(), out = $('#outside');
      if (!video.error) { if (vt < -0.02) { out.style.display = 'flex'; out.textContent = `The video starts ${(-vt).toFixed(2)} s from here`; }
        else if (vDur && vt > vDur + 0.02) { out.style.display = 'flex'; out.textContent = 'The video has ended; the signals continue'; }
        else out.style.display = 'none'; } }
  }

  // ---------------------------------------------------------------- clock
  function seek(t) {
    T = Math.min(D, Math.max(0, t));
    if (video && video.readyState >= 1) { const vt = Math.min(Math.max(T - VO(), 0), Math.max(0, (vDur || video.duration || 0) - 0.001)); if (Math.abs(video.currentTime - vt) > 0.001) video.currentTime = vt; }
    dirty = true;
  }
  function setPlaying(p) { playing = p; if (!p && video) video.pause(); if (p && T >= D - 0.01) seek(0);
    $('#play').textContent = p ? '❚❚ Pause' : '▶ Play'; lastTick = performance.now(); dirty = true; }
  function tick(now) {
    const dtw = (now - lastTick) / 1000; lastTick = now;
    if (playing && !pointerDown) {
      const vt = T - VO(), inVideo = video && !video.error && video.readyState >= 2 && vt >= 0 && vt < (vDur || video.duration) - 0.03;
      if (inVideo) {                       // the video is the clock
        video.playbackRate = rate;
        if (video.paused) { if (Math.abs(video.currentTime - vt) > 0.05) video.currentTime = vt; video.play().catch(() => {}); T += dtw * rate; }
        else if (!video.seeking) T = video.currentTime + VO();
      } else {                             // before or after the video, or no video: wall clock
        if (video && !video.paused) video.pause();
        T += dtw * rate;
      }
      if (T >= D) { T = D; setPlaying(false); }
      dirty = true;
    }
    if (dirty) { dirty = false; draw(); }
    requestAnimationFrame(tick);
  }

  // ---------------------------------------------------------------- controls
  const seekEl = $('#seek'); seekEl.max = D; seekEl.step = 0.001; let seeking = false, pointerDown = false;
  seekEl.addEventListener('input', () => { seeking = true; seek(+seekEl.value); });
  seekEl.addEventListener('change', () => { seeking = false; seekEl.blur(); });
  $('#play').onclick = () => setPlaying(!playing);
  const step = d => { setPlaying(false); seek(T + d); };
  $('#back').onclick = () => step(-1 / fps); $('#fwd').onclick = () => step(1 / fps);
  $('#rate').onchange = e => { rate = +e.target.value; if (video) video.playbackRate = rate; };
  document.addEventListener('keydown', e => { if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) && e.target !== seekEl) return;
    if (e.code === 'Space') { e.preventDefault(); setPlaying(!playing); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); step(e.shiftKey ? -1 : -1 / fps); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); step(e.shiftKey ? 1 : 1 / fps); } });
  const seg = (id, fn) => $(id).addEventListener('click', e => { if (!e.target.dataset.v) return; $$(id + ' button').forEach(b => b.classList.toggle('on', b === e.target)); fn(e.target.dataset.v); dirty = true; });
  seg('#modeSeg', v => { mode = v; raw = null; }); seg('#winSeg', v => { win = +v; raw = null; });
  if (!chans.length) $('#modeSeg').parentElement.style.display = 'none';

  // click / drag on the tracks moves the clock; the window stays put while dragging
  const at = (e, c) => (e.clientX - c.getBoundingClientRect().left);
  cv.addEventListener('pointerdown', e => { const x = at(e, cv); if (x < GL || x > GL + plotW()) return; pointerDown = true; frozen = view(); cv.setPointerCapture(e.pointerId); seek(tOf(x, frozen)); });
  cv.addEventListener('pointermove', e => { const x = at(e, cv), v = view();
    if (pointerDown) seek(tOf(Math.min(Math.max(x, GL), GL + plotW()), frozen));
    hoverT = (x >= GL && x <= GL + plotW()) ? tOf(x, v) : null; $('#hoverInfo').textContent = hoverT == null ? '' : 'pointer at ' + hoverT.toFixed(3) + ' s'; dirty = true; });
  const up = () => { pointerDown = false; frozen = null; lastTick = performance.now(); dirty = true; };
  cv.addEventListener('pointerup', up); cv.addEventListener('pointercancel', up);
  cv.addEventListener('pointerleave', () => { hoverT = null; $('#hoverInfo').textContent = ''; dirty = true; });
  let ovDown = false; const ovSeek = e => seek((Math.min(Math.max(at(e, ov), GL), GL + plotW()) - GL) / plotW() * D);
  ov.addEventListener('pointerdown', e => { ovDown = true; ov.setPointerCapture(e.pointerId); ovSeek(e); });
  ov.addEventListener('pointermove', e => { if (ovDown) ovSeek(e); }); ov.addEventListener('pointerup', () => ovDown = false);

  // offsets: applied at once on screen, written to the database on Save
  $('#vOff').value = vOff; $('#rOff').value = rOff;
  const offChanged = () => { vOff = +$('#vOff').value || 0; rOff = +$('#rOff').value || 0; $('#saveOff').disabled = false; $('#offMsg').textContent = 'Not saved yet'; seek(T); };
  $('#vOff').oninput = $('#rOff').oninput = offChanged;
  $$('button[data-n]').forEach(b => b.onclick = () => { const i = $('#' + b.dataset.n); i.value = (+i.value + +b.dataset.d).toFixed(2); offChanged(); });
  $('#saveOff').onclick = async () => { try { await api(`/api/records/${KEY}/offsets`, {method: 'POST', body: {video_offset_s: vOff, res_offset_s: rOff}});
    $('#saveOff').disabled = true; $('#offMsg').textContent = 'Saved'; } catch (e) { $('#offMsg').textContent = e.message; } };

  buildLanes(); requestAnimationFrame(tick);
  window.__viewer = {get T() { return T; }, seek, setPlaying, get video() { return video; }};   // handy in the browser console
})().catch(e => { const p = document.createElement('p'); p.className = 'note err'; p.textContent = 'The viewer could not load: ' + e.message; document.querySelector('main').prepend(p); });
