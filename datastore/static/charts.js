// Minimal SVG charts with a hover read-out. No external library, works offline.
const PALETTE = ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#6250d6', '#e34948'];
const Charts = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const el = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; };
  function ticks(lo, hi, n) {
    if (!(hi > lo)) { hi = lo + 1; }
    const raw = (hi - lo) / n, mag = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / mag;
    const step = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * mag, out = [];
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-6; v += step) out.push(+v.toFixed(10));
    return out;
  }
  const num = v => v == null ? '–' : Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : Math.abs(v) >= 1 ? v.toFixed(2) : +v.toPrecision(3) + '';

  function line(box, o) {
    box.innerHTML = ''; box.classList.add('chart');
    const series = o.series.filter(s => s.y && s.y.some(v => v != null));
    if (!series.length) { box.innerHTML = '<p class="muted small">No data.</p>'; return; }
    if (series.length > 1 || o.legend) {
      const lg = document.createElement('div'); lg.className = 'legend';
      lg.innerHTML = series.map(s => `<span><i style="background:${s.color}"></i>${s.name}</span>`).join(''); box.appendChild(lg);
    }
    const W = Math.max(320, box.clientWidth || 640), H = o.height || 250, m = {l: 54, r: 14, t: 8, b: 36};
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img', 'aria-label': o.title || 'chart'}, box);
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const s of series) for (let i = 0; i < s.x.length; i++) { const v = s.y[i]; if (v == null) continue;
      if (s.x[i] < x0) x0 = s.x[i]; if (s.x[i] > x1) x1 = s.x[i]; if (v < y0) y0 = v; if (v > y1) y1 = v; }
    if (o.xDomain) [x0, x1] = o.xDomain;
    if (o.yZero !== false) y0 = Math.min(0, y0);
    const pad = (y1 - y0) * 0.06 || 1; y1 += pad; if (y0 < 0 || o.yZero === false) y0 -= pad;
    const sx = v => m.l + (v - x0) / (x1 - x0 || 1) * (W - m.l - m.r), sy = v => H - m.b - (v - y0) / (y1 - y0) * (H - m.t - m.b);
    for (const t of ticks(y0, y1, 5)) {
      el('line', {x1: m.l, x2: W - m.r, y1: sy(t), y2: sy(t), stroke: t === 0 ? '#c3c2b7' : '#e1e0d9', 'stroke-width': 1}, svg);
      el('text', {x: m.l - 7, y: sy(t) + 4, 'text-anchor': 'end', 'font-size': 11, fill: '#898781'}, svg).textContent = num(t);
    }
    for (const t of (o.xTicks || ticks(x0, x1, Math.max(4, Math.floor(W / 110))))) {
      el('line', {x1: sx(t), x2: sx(t), y1: H - m.b, y2: H - m.b + 4, stroke: '#c3c2b7'}, svg);
      el('text', {x: sx(t), y: H - m.b + 16, 'text-anchor': 'middle', 'font-size': 11, fill: '#898781'}, svg).textContent = o.xFmt ? o.xFmt(t) : num(t);
    }
    el('line', {x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, stroke: '#c3c2b7'}, svg);
    if (o.xLabel) el('text', {x: (m.l + W - m.r) / 2, y: H - 4, 'text-anchor': 'middle', 'font-size': 11.5, fill: '#52514e'}, svg).textContent = o.xLabel;
    if (o.yLabel) el('text', {x: 12, y: (H - m.b + m.t) / 2, 'text-anchor': 'middle', 'font-size': 11.5, fill: '#52514e', transform: `rotate(-90 12 ${(H - m.b + m.t) / 2})`}, svg).textContent = o.yLabel;
    for (const s of series) {
      let d = '', pen = false;
      for (let i = 0; i < s.x.length; i++) { const v = s.y[i]; if (v == null) { pen = false; continue; }
        d += (pen ? 'L' : 'M') + sx(s.x[i]).toFixed(1) + ' ' + sy(v).toFixed(1); pen = true; }
      el('path', {d, fill: 'none', stroke: s.color, 'stroke-width': s.width || 2, 'stroke-linejoin': 'round', 'stroke-dasharray': s.dash || ''}, svg);
    }
    // hover: crosshair + values of every series at the nearest x
    const cross = el('line', {y1: m.t, y2: H - m.b, stroke: '#52514e', 'stroke-width': 1, visibility: 'hidden'}, svg);
    const dots = series.map(s => el('circle', {r: 4, fill: s.color, stroke: '#fcfcfb', 'stroke-width': 2, visibility: 'hidden'}, svg));
    const tip = document.createElement('div'); tip.className = 'tip'; box.appendChild(tip);
    const hit = el('rect', {x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: 'transparent'}, svg);
    const ref = series[0].x;
    hit.addEventListener('pointermove', e => {
      const r = svg.getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width, xv = x0 + (px - m.l) / (W - m.l - m.r) * (x1 - x0);
      let bi = 0, bd = Infinity; for (let i = 0; i < ref.length; i++) { const dd = Math.abs(ref[i] - xv); if (dd < bd) { bd = dd; bi = i; } }
      cross.setAttribute('x1', sx(ref[bi])); cross.setAttribute('x2', sx(ref[bi])); cross.setAttribute('visibility', 'visible');
      let html = `<b>${o.xFmt ? o.xFmt(ref[bi]) : num(ref[bi])}${o.xUnit || ''}</b>`;
      series.forEach((s, k) => { let j = bi; if (s.x !== ref) { let d2 = Infinity; for (let i = 0; i < s.x.length; i++) { const dd = Math.abs(s.x[i] - ref[bi]); if (dd < d2) { d2 = dd; j = i; } } }
        const v = s.y[j];
        if (v == null) dots[k].setAttribute('visibility', 'hidden');
        else { dots[k].setAttribute('cx', sx(s.x[j])); dots[k].setAttribute('cy', sy(v)); dots[k].setAttribute('visibility', 'visible'); }
        html += `<br><i style="background:${s.color}"></i>${s.name}: ${o.yFmt ? o.yFmt(v) : num(v)}${v == null ? '' : (o.yUnit || '')}`; });
      tip.innerHTML = html; tip.style.display = 'block';
      const bx = box.getBoundingClientRect(); let left = e.clientX - bx.left + 14; if (left + tip.offsetWidth > bx.width) left = e.clientX - bx.left - tip.offsetWidth - 14;
      tip.style.left = left + 'px'; tip.style.top = (e.clientY - bx.top - 10) + 'px';
    });
    hit.addEventListener('pointerleave', () => { tip.style.display = 'none'; cross.setAttribute('visibility', 'hidden'); dots.forEach(d => d.setAttribute('visibility', 'hidden')); });
  }

  // horizontal bars: one value per named item, one colour (the labels carry identity)
  function hbar(box, o) {
    box.innerHTML = ''; box.classList.add('chart');
    const W = Math.max(320, box.clientWidth || 640), rowH = 26, m = {l: Math.min(200, 12 + 7 * Math.max(...o.labels.map(l => l.length))), r: 64, t: 4, b: 26};
    const H = m.t + m.b + rowH * o.labels.length, max = Math.max(...o.values.map(v => v || 0)) || 1;
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img', 'aria-label': o.title || 'bar chart'}, box);
    const sx = v => m.l + v / max * (W - m.l - m.r);
    for (const t of ticks(0, max, 4)) { if (t > max) continue;
      el('line', {x1: sx(t), x2: sx(t), y1: m.t, y2: H - m.b, stroke: t === 0 ? '#c3c2b7' : '#e1e0d9'}, svg);
      el('text', {x: sx(t), y: H - m.b + 15, 'text-anchor': 'middle', 'font-size': 11, fill: '#898781'}, svg).textContent = num(t); }
    if (o.xLabel) el('text', {x: W - 2, y: H - m.b + 15, 'text-anchor': 'end', 'font-size': 11.5, fill: '#52514e'}, svg).textContent = o.xLabel;
    const tip = document.createElement('div'); tip.className = 'tip'; box.appendChild(tip);
    o.labels.forEach((lab, i) => { const y = m.t + i * rowH, v = o.values[i] || 0, w = Math.max(1, sx(v) - m.l);
      el('text', {x: m.l - 8, y: y + rowH / 2 + 4, 'text-anchor': 'end', 'font-size': 12, fill: '#0b0b0b'}, svg).textContent = lab;
      const r = Math.min(4, w); // rounded data end, flat at the baseline
      el('path', {d: `M${m.l} ${y + 5}h${w - r}a${r} ${r} 0 0 1 ${r} ${r}v${rowH - 10 - 2 * r}a${r} ${r} 0 0 1 ${-r} ${r}h${-(w - r)}z`, fill: o.color || PALETTE[0]}, svg);
      el('text', {x: sx(v) + 6, y: y + rowH / 2 + 4, 'font-size': 11.5, fill: '#52514e'}, svg).textContent = num(o.values[i]);
      const hit = el('rect', {x: 0, y, width: W, height: rowH, fill: 'transparent'}, svg);
      hit.addEventListener('pointermove', e => { const bx = box.getBoundingClientRect(); tip.innerHTML = `<b>${lab}</b><br>${num(o.values[i])} ${o.unit || ''}${o.extra ? '<br>' + o.extra[i] : ''}`;
        tip.style.display = 'block'; tip.style.left = Math.min(e.clientX - bx.left + 14, bx.width - tip.offsetWidth) + 'px'; tip.style.top = (e.clientY - bx.top + 12) + 'px'; });
      hit.addEventListener('pointerleave', () => tip.style.display = 'none'); });
  }
  return {line, hbar, ticks, num};
})();
