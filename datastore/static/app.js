// Small helpers shared by every page.
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => [...(el || document).querySelectorAll(s)];
async function api(url, opts) {
  if (opts && opts.body && typeof opts.body !== 'string') { opts.body = JSON.stringify(opts.body); opts.headers = {'Content-Type': 'application/json'}; }
  const r = await fetch(url, opts); let j = {};
  try { j = await r.json(); } catch (e) {}
  if (r.status === 401 && !/^\/(login|setup)/.test(location.pathname)) { location = '/login?next=' + encodeURIComponent(location.pathname + location.search); }
  if (!r.ok) throw new Error(j.error || ('Request failed (' + r.status + ')'));
  return j;
}
function fmtSize(n) { const u = ['B', 'KB', 'MB', 'GB']; let i = 0; while (n >= 1024 && i < 3) { n /= 1024; i++; } return (i ? n.toFixed(1) : n) + ' ' + u[i]; }
function fmtTime(s) { if (s == null || isNaN(s)) return '–'; const m = Math.floor(s / 60); return m + ':' + (s - m * 60).toFixed(2).padStart(5, '0'); }
function watchJob(id, onUpdate, onEnd) {
  const tick = async () => {
    let j; try { j = await api('/api/jobs/' + id); } catch (e) { return setTimeout(tick, 2000); }
    onUpdate(j);
    if (j.status === 'done' || j.status === 'failed') return onEnd && onEnd(j);
    setTimeout(tick, 700);
  }; tick();
}
// service lights in the header
(async () => { try { const s = await api('/api/status'); const el = $('#svc'); if (!el) return;
  el.innerHTML = [['PostgreSQL', s.postgres], ['Redis', s.redis], ['Worker', s.worker]]
    .map(([n, ok]) => `<span title="${n}: ${ok ? 'running' : 'not running'}"><span class="dot ${ok ? 'ok' : 'bad'}"></span>${n}</span>`).join(''); } catch (e) {} })();
