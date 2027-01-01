// Language switch: English (as written in the pages) or Traditional Chinese.
// The pages stay in English; when Chinese is chosen, every piece of text on the page is looked
// up in the dictionary (static/i18n-zh.js) and replaced, also text that scripts add later.
// Text with no entry stays in English, so a missing translation never breaks a page.
(function () {
  const DEFAULT = 'zh';                                   // shown until someone picks with the Language button: 'zh' or 'en'
  let lang = DEFAULT;
  try { const v = localStorage.getItem('emgds_lang'); if (v === 'zh' || v === 'en') lang = v; } catch (e) {}
  const dict = window.I18N_ZH || {}, rules = window.I18N_ZH_RE || [];
  const norm = s => s.replace(/\s+/g, ' ').trim();
  // Muscle (EMG channel) names: "Vastus_medialis_R", "R Vastus Lateralis", "S01_Biceps femoris" ...
  // are recognised wherever they stand, also inside a sentence or a list, and written in Chinese
  // with the side in front (右股內側肌). The list of muscles is in i18n-zh.js (I18N_ZH_MUSCLES).
  const muscles = window.I18N_ZH_MUSCLES || {};
  const mnames = Object.keys(muscles).sort((a, b) => b.length - a.length);
  const SIDE = {r: '右', right: '右', rt: '右', l: '左', left: '左', lt: '左'};
  const B0 = '(?<![A-Za-z0-9])', B1 = '(?![A-Za-z0-9])', SD = '(R|L|Right|Left|Rt|Lt)';   // "_" separates words here
  const mre = mnames.length ? new RegExp('(?:' + B0 + '(S\\d+)[_ ])?(?:' + B0 + SD + '[_ ])?' + B0 + '(' +
    mnames.map(n => n.replace(/ /g, '[_ ]')).join('|') + ')' + B1 + '(?:[_ ]' + SD + B1 + ')?', 'gi') : null;
  function muscle(s) {
    if (!mre) return s;
    return s.replace(mre, (m, sensor, pre, name, post) => {
      const zh = muscles[name.toLowerCase().replace(/_/g, ' ')];
      if (!zh) return m;
      return (SIDE[(post || pre || '').toLowerCase()] || '') + zh + (sensor ? '（' + sensor + '）' : '');
    });
  }
  function tr(s) {
    if (lang !== 'zh' || s == null) return s;
    const k = norm(String(s));
    if (!k) return s;
    if (dict[k] != null) return dict[k];
    for (const [re, to] of rules) if (re.test(k)) return muscle(k.replace(re, to));
    const step = /^(\d{8}_\d{6}_\w+): (.+)$/.exec(k);               // "record key: what the worker is doing"
    if (step && dict[step[2]] != null) return step[1] + '：' + dict[step[2]];
    const m = muscle(k);
    return m !== k ? m : s;
  }
  window.T = tr;
  window.LANG = lang;
  const SKIP = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'PRE', 'CODE', 'KBD']);
  const ATTRS = ['placeholder', 'title', 'aria-label'];
  function skip(el) { for (; el && el.nodeType === 1; el = el.parentNode) if (SKIP.has(el.tagName) || el.classList.contains('mono') || el.hasAttribute('data-i18n-skip')) return true; return false; }
  function text(n) {
    if (n.__i18n === n.nodeValue) return;                 // already done
    const raw = n.nodeValue, k = norm(raw);
    if (!k || !/[A-Za-z]/.test(k)) return;
    const t = tr(k);
    if (t !== k && t !== raw) { n.nodeValue = raw.replace(/^(\s*)[\s\S]*?(\s*)$/, (m, a, b) => a + t + b); n.__i18n = n.nodeValue; }
  }
  function apply(root) {
    if (lang !== 'zh' || !root) return;
    if (root.nodeType === 3) { if (!skip(root.parentNode)) text(root); return; }
    if (root.nodeType !== 1 || skip(root)) return;
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {acceptNode: n => skip(n.parentNode) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
    for (let n = w.nextNode(); n; n = w.nextNode()) text(n);
    for (const el of [root, ...root.querySelectorAll('[placeholder],[title],[aria-label]')])
      for (const a of ATTRS) { const v = el.getAttribute && el.getAttribute(a); if (v) { const t = tr(v); if (t !== v) el.setAttribute(a, t); } }
  }
  function button() {
    const b = document.getElementById('lang');
    if (!b) return;
    b.textContent = lang === 'zh' ? '語言：繁體中文' : 'Language: English';
    b.title = lang === 'zh' ? 'Switch to English' : '切換為繁體中文';
    b.onclick = () => { try { localStorage.setItem('emgds_lang', lang === 'zh' ? 'en' : 'zh'); } catch (e) {} location.reload(); };
  }
  document.addEventListener('DOMContentLoaded', () => {
    document.documentElement.lang = lang === 'zh' ? 'zh-Hant' : 'en';
    button();
    if (lang !== 'zh') return;
    if (document.title) document.title = document.title.split(' · ').map(tr).join(' · ');
    apply(document.body);
    new MutationObserver(ms => { for (const m of ms) { if (m.type === 'characterData') apply(m.target); else m.addedNodes.forEach(apply); } })
      .observe(document.body, {childList: true, subtree: true, characterData: true});
  });
})();
