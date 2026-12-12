/* Combined analysis on video cycles: one view per section tab.
 *
 * Reports store each muscle's angle relative to its own pedal.
 * At the same instant the two pedals are 180 degrees apart.
 */
(() => {
  const root = document.querySelector('.video-cycle-combined');
  if (!root || !window.echarts) return;
  const report = JSON.parse(root.dataset.report);
  const section = root.dataset.section;
  const summary = report.summary || [];
  const profiles = report.profiles || [];
  const cycles = report.cycles || [];
  const bins = report.settings?.bins || 24;
  const referenceSide = report.sync?.video_reference_side === 'L' ? 'L' : 'R';
  const sideName = side => side === 'L' ? '左' : '右';
  const reference = sideName(referenceSide);
  const otherSide = sideName(referenceSide === 'L' ? 'R' : 'L');
  const BLUE = '#1684d7', RED = '#d13438';
  const ANGLES = [0, 45, 90, 135, 180, 225, 270, 315];
  const PHASE_COLORS = [BLUE, '#e95f54', '#7e57c2', '#00897b', '#f39c12', '#5c6bc0', '#43a047', '#c2185b'];
  const HALF_WINDOW = 15;                    // ±15° around each chosen angle
  const PREFERRED = ['RF', 'VM', 'VL', 'BF', 'GAS', 'SOL', 'TA'];
  const measured = report.sync?.angle_source === 'measured';
  const angleAxis = side => `踩踏角度（°，0° = ${sideName(side)}腳最高點）`;

  const finite = value => Number.isFinite(Number(value)) && value !== null ? Number(value) : null;
  const fmt = (value, digits = 2) => finite(value) == null ? '—' : Number(value).toFixed(digits);
  const signed = (value, digits = 2) => finite(value) == null ? '—' : `${value >= 0 ? '+' : ''}${Number(value).toFixed(digits)}`;
  const average = values => values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
  const rolling = (values, span, minimum = 1) => values.map((_, index) => {
    const valid = values.slice(Math.max(0, index - Math.floor(span / 2)), index + Math.ceil(span / 2))
      .filter(value => finite(value) != null);
    return valid.length >= minimum ? average(valid) : null;
  });
  const circular = (a, b) => Math.abs(((a - b + 540) % 360) - 180);
  const name = row => row.location_zh || row.channel_label || row.channel;
  const profile = (channel, phase) => profiles.filter(row => row.channel === channel && row.phase === phase)
    .sort((a, b) => a.angle_deg - b.angle_deg);
  const interval = (row, suffix = '') => {
    const onset = finite(row[`active_onset_deg${suffix}`]), offset = finite(row[`active_offset_deg${suffix}`]);
    return onset == null || offset == null ? '—' : `${fmt(onset, 0)}°–${fmt(offset, 0)}°`;
  };
  const muscles = [...new Set(summary.map(row => row.muscle).filter(Boolean))].sort((a, b) =>
    (PREFERRED.indexOf(a) < 0 ? 99 : PREFERRED.indexOf(a)) - (PREFERRED.indexOf(b) < 0 ? 99 : PREFERRED.indexOf(b)));
  const muscleLabel = muscle => {
    const row = summary.find(item => item.muscle === muscle);
    return row?.location_zh ? row.location_zh.replace(/^[左右]/, '') : muscle;
  };
  const storedMuscle = `cycle-muscle:${location.pathname}`;

  const element = (tag, attributes = {}, text) => {
    const node = document.createElement(tag);
    Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
    if (text != null) node.textContent = text;
    return node;
  };
  const chartBox = (id, height = 420) => element('div', { id, class: 'qt-chart', style: `height:${height}px` });
  // One ResizeObserver for every chart, so redraws never add observers.
  const resizer = window.ResizeObserver
    ? new ResizeObserver(entries => entries.forEach(entry => echarts.getInstanceByDom(entry.target)?.resize())) : null;
  const chart = node => {
    let instance = echarts.getInstanceByDom(node);
    if (!instance) { instance = echarts.init(node); resizer?.observe(node); }
    requestAnimationFrame(() => instance.resize());
    return instance;
  };
  const toolbox = (instance, title) => window.EmgCharts?.toolbox(instance, title) || {};
  const select = (id, label, options, onChange) => {
    const wrap = element('label', {}, `${label} `);
    const control = element('select', { id, class: 'form-select form-select-sm' });
    options.forEach(([value, text]) => control.add(new Option(text, value)));
    control.addEventListener('change', () => onChange(control.value));
    wrap.append(control);
    return [wrap, control];
  };
  const muscleSelect = (id, onChange, all = false) => select(id, '肌肉', [
    ...(all ? [['', '所有肌肉']] : []), ...muscles.map(muscle => [muscle, muscleLabel(muscle)])], onChange);
  const deadCentres = side => ({ silent: true, symbol: 'none', label: { show: true, position: 'insideEndTop', fontSize: 11 },
    lineStyle: { type: 'dotted', color: '#777' },
    data: [{ xAxis: 0, label: { formatter: `${sideName(side)}腳最高點` } }, { xAxis: 180, label: { formatter: `${sideName(side)}腳最低點` } }] });
  const phaseLine = (title, series, instance, side) => ({
    title: { text: title, left: 'center' }, toolbox: toolbox(instance, title),
    tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${Number(value).toFixed(2)}%` },
    legend: { type: 'scroll', top: 62 }, grid: { left: 75, right: 28, top: 105, bottom: 65, containLabel: true },
    xAxis: { type: 'value', min: 0, max: 360, interval: 45, name: angleAxis(side), nameLocation: 'middle', nameGap: 32 },
    yAxis: { type: 'value', min: 0, max: 105, name: '相對活化（%）', nameLocation: 'middle', nameGap: 48 }, series,
  });
  const profileSeries = (rows, phase, label) => ({
    name: label, type: 'line', showSymbol: false,
    lineStyle: { width: 2, color: phase === 'start' ? BLUE : RED }, itemStyle: { color: phase === 'start' ? BLUE : RED },
    data: rows.map(row => [row.angle_deg, finite(row.mean_percent)]),
  });
  // Shade an activation interval, splitting it when it wraps past 360°.
  const intervalArea = (row, suffix, color) => {
    const onset = finite(row?.[`active_onset_deg${suffix}`]), offset = finite(row?.[`active_offset_deg${suffix}`]);
    if (onset == null || offset == null) return [];
    const style = { color };
    return onset < offset ? [[{ xAxis: onset, itemStyle: style }, { xAxis: offset }]]
      : [[{ xAxis: onset, itemStyle: style }, { xAxis: 360 }], [{ xAxis: 0, itemStyle: style }, { xAxis: offset }]];
  };

  const first = summary[0];
  const phaseRange = (phase, fallback) => {
    const selected = (report.cycles || []).filter(row => row.channel === first?.channel && row.phase === phase);
    return selected.length
      ? [Math.min(...selected.map(row => row.start_s)), Math.max(...selected.map(row => row.end_s))]
      : fallback;
  };
  const startWindow = phaseRange('start', first?.start_window_s);
  const endWindow = phaseRange('end', first?.end_window_s);
  // Keep the shared calculation details available without crowding each view.
  const note = element('details', { class: 'video-cycle-method' });
  const noteTrigger = element('summary', { 'aria-label': '查看分析方式與前後段範圍', title: '分析方式與前後段範圍' });
  noteTrigger.append(element('i', { class: 'bi bi-question-circle', 'aria-hidden': 'true' }));
  note.append(noteTrigger);
  const noteList = element('ul', { class: 'video-cycle-method-list' });
  const noteItems = [
    `分析圈數：${report.sync.valid_cycles} 圈`,
    measured
      ? `踩踏角度：由影片量測，每圈最低點為 180°，中間依腳踝繞曲柄的位置計算；最低點一致性 ±${fmt(report.sync.crank_bdc_sd_deg, 0)}°。`
      : '踩踏角度：影片軌跡無法量測，依時間比例估計。',
    `影片追蹤${reference}腳，同一時間${otherSide}腳的角度相差 180°。各肌肉的角度以同側腳為準（0° 為最高點，180° 為最低點）。`,
    ...(startWindow && endWindow ? [
      `前段：前 1/3 的圈（EMG ${fmt(startWindow[0], 1)}–${fmt(startWindow[1], 1)} 秒，${first.n_start} 圈）`,
      `後段：後 1/3 的圈（EMG ${fmt(endWindow[0], 1)}–${fmt(endWindow[1], 1)} 秒，${first.n_end} 圈）`,
    ] : []),
    '活化區間：平均曲線高於「最低值 + 20% 振幅」的最長連續角度範圍。',
    '肌肉活化程度：以這次測試中該肌肉較高的訊號作為 100%，顯示各角度的相對程度。不同肌肉的百分比不能直接比較實際出力。',
  ];
  noteItems.forEach(item => noteList.append(element('li', {}, item)));
  note.append(noteList);
  document.querySelector('.video-cycle-method-slot')?.append(note);
  root.replaceChildren();
  if (section === 'cycle') {
    const target = document.querySelector('.video-emg-report .video-emg-table');
    if (target) {
      if (summary.length) {
        const table = element('table', { class: 'table table-sm feature-table video-emg-summary-table' });
        const header = table.createTHead().insertRow();
        ['肌肉', '前段 RMS mV', '後段 RMS mV', 'RMS 變化 %', 'MDF 變化 Hz', '活化區間（前段）', '活化區間（後段）', '活化比例 %',
          'RMS 斜率 %/min', 'MDF 斜率 Hz/min', 'p (EMG)', 'p (MDF)'].forEach(label => {
          const cell = document.createElement('th'); cell.textContent = label; header.append(cell);
        });
        const body = table.createTBody();
        summary.forEach(row => {
          const tr = body.insertRow();
          [row.location_zh || row.channel_label, fmt(row.rms_mv_start, 3), fmt(row.rms_mv_end, 3),
            fmt(row.rms_change_percent), fmt(row.mdf_change_hz), interval(row, '_start'), interval(row, '_end'),
            fmt(row.active_duty_pct, 1), fmt(row.rms_slope_percent_per_min), fmt(row.mdf_slope_hz_per_min),
            fmt(row.p_mean, 4), fmt(row.p_mdf, 4)].forEach(value => {
            const cell = tr.insertCell(); cell.textContent = value;
          });
          [row.p_mean, row.p_mdf].forEach((raw, offset) => {
            const value = finite(raw);
            if (value != null && value < .01) tr.cells[10 + offset].classList.add('cycle-significant');
          });
        });
        target.replaceChildren(table);
      } else {
        target.textContent = '前段與後段各需至少兩圈才能比較。';
      }
    }
  }
  if (!summary.length && section !== 'cycle') {   // the per-cycle view needs no early/late summary
    root.append(element('p', {}, '前段與後段各需至少兩圈才能比較。'));
    return;
  }

  const views = {
    muscle() {
      const controls = element('div', { class: 'angle-chart-controls' });
      const label = element('p', { class: 'video-chart-explanation' });
      const box = chartBox('cycle-detail-chart', 440);
      const [wrap, control] = select('cycle-detail-muscle', '肌肉', summary.map(row => [row.channel, name(row)]), value => draw(value));
      const saved = sessionStorage.getItem(storedMuscle);
      if (saved && summary.some(row => row.channel === saved)) control.value = saved;
      controls.append(wrap); root.append(controls, box, label);
      function draw(channel) {
        const row = summary.find(item => item.channel === channel); if (!row) return;
        sessionStorage.setItem(storedMuscle, channel);
        label.textContent = `${name(row)}｜前段 ${row.n_start} 圈、後段 ${row.n_end} 圈。RMS ${fmt(row.rms_mv_start, 3)} → ${fmt(row.rms_mv_end, 3)} mV（${signed(row.rms_change_percent)}%）；`
          + `峰值角度 ${fmt(row.peak_angle_start, 0)}° → ${fmt(row.peak_angle_end, 0)}°；活化區間 ${interval(row, '_start')} → ${interval(row, '_end')}（藍＝前段、紅＝後段）。`;
        const series = [['start', '前段', row.peak_angle_start], ['end', '後段', row.peak_angle_end]].map(([phase, text, peak]) => ({
          ...profileSeries(profile(channel, phase), phase, `${text}（峰值 ${fmt(peak, 0)}°）`),
          markLine: { silent: true, symbol: 'none', label: { show: false },
            data: [{ xAxis: finite(peak) ?? 0, lineStyle: { type: 'dashed', color: phase === 'start' ? BLUE : RED } }] },
          markArea: { silent: true, data: intervalArea(row, `_${phase}`, phase === 'start' ? '#1684d714' : '#d1343814') },
        }));
        series.push({ type: 'line', data: [], markLine: deadCentres(row.side) });
        const instance = chart(box);
        instance.setOption(phaseLine(`肌肉曲線：${name(row)}`, series, instance, row.side), true);
      }
      draw(control.value);
    },

    phase() {
      const controls = element('div', { class: 'angle-chart-controls' });
      const wrap = element('label', {}, `${reference}腳踩踏角度 ° `);
      const input = element('input', { id: 'cycle-phase-input', type: 'number', min: '0', max: '359', step: '5', class: 'form-control form-control-sm' });
      const key = `cycle-angle:${location.pathname}`;
      input.value = sessionStorage.getItem(key) || '0';
      const text = element('p', { class: 'video-chart-explanation' });
      const box = chartBox('cycle-phase-chart', Math.max(360, 40 + summary.length * 34));
      wrap.append(input); controls.append(wrap); root.append(controls, box, text);
      const valueAt = (rows, angle) => average(rows.filter(row => circular(row.angle_deg, angle) <= HALF_WINDOW + 1e-9)
        .map(row => finite(row.mean_percent)).filter(value => value != null));
      const draw = () => {
        const angle = Math.max(0, Math.min(359, Number(input.value) || 0));
        input.value = String(angle); sessionStorage.setItem(key, String(angle));
        const oppositeAngle = (angle + 180) % 360;
        const rows = summary.map(row => {
          const sideAngle = row.side === referenceSide ? angle : oppositeAngle;
          return { ...row, start: valueAt(profile(row.channel, 'start'), sideAngle),
            end: valueAt(profile(row.channel, 'end'), sideAngle) };
        })
          .sort((a, b) => (b.end ?? -1) - (a.end ?? -1));
        const top = rows[0];
        text.textContent = `同一踩踏位置：${reference}腳 ${angle}°、${otherSide}腳 ${oppositeAngle}°（各取 ±${HALF_WINDOW}°）`
          + (top?.end != null ? `｜後段相對活化最高：${name(top)} ${fmt(top.end, 1)}%。` : '。');
        const instance = chart(box);
        instance.setOption({
          title: { text: `${reference}腳 ${angle}°／${otherSide}腳 ${oppositeAngle}° 的肌肉活化`, left: 'center' },
          toolbox: toolbox(instance, `${reference}腳 ${angle}°、${otherSide}腳 ${oppositeAngle}° 肌肉活化`),
          tooltip: { trigger: 'axis' }, legend: { top: 36 }, grid: { left: 24, right: 28, top: 72, bottom: 56, containLabel: true },
          xAxis: { type: 'value', min: 0, max: 105, name: '肌肉活化程度（%）', nameLocation: 'middle', nameGap: 32 },
          yAxis: { type: 'category', inverse: true, data: rows.map(name), axisLabel: { width: 230, overflow: 'truncate' } },
          series: [{ name: '前段', type: 'bar', barMaxWidth: 12, itemStyle: { color: BLUE }, data: rows.map(row => row.start) },
            { name: '後段', type: 'bar', barMaxWidth: 12, itemStyle: { color: RED }, data: rows.map(row => row.end) }],
        }, true);
      };
      input.addEventListener('input', draw); draw();
    },

    heatmap() {
      const box = chartBox('cycle-heatmap-chart', Math.max(460, 160 + summary.length * 30));
      root.append(box);
      const centers = Array.from({ length: bins }, (_, index) => (index + .5) * 360 / bins);
      const index = new Map(summary.map((row, position) => [row.channel, position]));
      const data = profiles.filter(row => row.phase === 'all' && index.has(row.channel)).map(row =>
        [Math.min(bins - 1, Math.floor(row.angle_deg * bins / 360)), index.get(row.channel), finite(row.mean_percent)])
        .filter(item => item[2] != null);
      const instance = chart(box);
      instance.setOption({
        title: { text: '肌群踩踏角度', left: 'center', textStyle: { fontSize: 18 } }, toolbox: toolbox(instance, '肌群踩踏角度'),
        tooltip: { formatter: item => `${name(summary[item.value[1]])}<br>${Math.round(item.value[0] * 360 / bins)}°–${Math.round((item.value[0] + 1) * 360 / bins)}°：肌肉活化程度 ${fmt(item.value[2], 1)}%` },
        grid: { left: 24, right: 35, top: 42, bottom: 132, containLabel: true },
        xAxis: { type: 'category', data: centers.map((_, k) => `${Math.round(k * 360 / bins)}°`),
          name: '各肌肉同側腳的踩踏角度（0° 為該腳最高點）', nameLocation: 'middle', nameGap: 35,
          axisLabel: { interval: 2 } },
        yAxis: { type: 'category', inverse: true, data: summary.map(name), axisLabel: { width: 230, overflow: 'truncate' } },
        // CET-L4 (ColorCET, CC BY 4.0), as in the previous report.
        visualMap: { min: 0, max: 100, orient: 'horizontal', left: 'center', bottom: 8,
          text: ['活化較高', '活化較低'], textGap: 10, calculable: false,
          inRange: { color: ['#000000', '#490100', '#7a0200', '#b00600', '#e71000', '#fb6200', '#fd9e00', '#ffd100', '#ffff00'] } },
        series: [{ type: 'heatmap', data, progressive: 0, itemStyle: { borderWidth: 0 } }],
      }, true);
    },

    profiles() {
      const controls = element('div', { class: 'angle-chart-controls' });
      const grid = element('div', { class: 'row g-3' });
      const boxes = { L: chartBox('cycle-profile-left'), R: chartBox('cycle-profile-right') };
      const details = { L: element('p', { class: 'video-chart-explanation' }), R: element('p', { class: 'video-chart-explanation' }) };
      for (const side of ['L', 'R']) { const column = element('div', { class: 'col-lg-6' }); column.append(boxes[side], details[side]); grid.append(column); }
      const draw = muscle => {
        for (const side of ['L', 'R']) {
          const row = summary.find(item => item.muscle === muscle && item.side === side);
          const instance = chart(boxes[side]);
          if (!row) { instance.clear(); details[side].textContent = '此側沒有肌肉資料。'; continue; }
          details[side].textContent = `${name(row)}｜前段 ${row.n_start} 圈、後段 ${row.n_end} 圈。RMS ${fmt(row.rms_mv_start, 3)} → ${fmt(row.rms_mv_end, 3)} mV（${signed(row.rms_change_percent)}%）；峰值角度 ${fmt(row.peak_angle_start, 0)}° → ${fmt(row.peak_angle_end, 0)}°；活化區間 ${interval(row, '_start')} → ${interval(row, '_end')}（藍＝前段、紅＝後段）。`;
          const series = ['start', 'end'].map(phase => ({ ...profileSeries(profile(row.channel, phase), phase, phase === 'start' ? '前段' : '後段'),
            markLine: { silent: true, symbol: 'none', label: { show: false }, data: [{ xAxis: finite(row[`peak_angle_${phase}`]) ?? 0, lineStyle: { type: 'dashed', color: phase === 'start' ? BLUE : RED } }] },
            markArea: { silent: true, data: intervalArea(row, `_${phase}`, phase === 'start' ? '#1684d714' : '#d1343814') } }));
          series.push({ type: 'line', data: [], markLine: deadCentres(side) });
          instance.setOption(phaseLine(`${sideName(side)}：${row.location_zh}`, series, instance, side), true);
        }
      };
      const [wrap, control] = muscleSelect('cycle-profile-muscle', draw);
      controls.append(wrap); root.append(controls, grid); draw(control.value);
    },

    polar() {
      const controls = element('div', { class: 'angle-chart-controls' });
      const grid = element('div', { class: 'angle-polar-grid' });
      const draw = channel => {
        grid.querySelectorAll('.qt-chart').forEach(node => { resizer?.unobserve(node); echarts.getInstanceByDom(node)?.dispose(); });
        grid.replaceChildren();
        summary.filter(row => !channel || row.channel === channel).forEach((row, index) => {
          const node = element('div', { id: `cycle-polar-${index}`, class: 'qt-chart angle-polar-card' });
          grid.append(node);
          const instance = chart(node);
          instance.setOption({
            title: { text: name(row), left: 'center', top: 18 }, toolbox: { ...toolbox(instance, `${name(row)} 圓形角度圖`), top: 88, right: 10 },
            legend: { top: 64, left: 'center', itemGap: 24 }, tooltip: { trigger: 'item' },
            polar: { center: ['50%', '63%'], radius: '48%' },
            // Each muscle's side has its own 0° at the top.
            angleAxis: { type: 'value', min: 0, max: 360, interval: 45, startAngle: 90, clockwise: true,
              axisLabel: { formatter: value => value === 0 ? `0° ${sideName(row.side)}腳最高點` : `${value}°` } },
            radiusAxis: { min: 0, max: 105, interval: 25 },
            series: [['start', '前段', BLUE], ['end', '後段', RED]].map(([phase, label, color]) => {
              const points = profile(row.channel, phase).map(item => [finite(item.mean_percent), item.angle_deg]);
              if (points.length) points.push([points[0][0], points[0][1] + 360]);
              return { name: label, type: 'line', coordinateSystem: 'polar', showSymbol: false, lineStyle: { color, width: 2 }, itemStyle: { color }, data: points };
            }),
          }, true);
        });
      };
      const [wrap, control] = select('cycle-polar-muscle', '肌肉', [['', '所有肌肉'], ...summary.map(row => [row.channel, name(row)])], draw);
      controls.append(wrap); root.append(controls, grid); draw(control.value);
    },

    // 逐圈 EMG: where in each revolution a muscle fires. Polar scatter — angle =
    // crank angle (0° = TDC at the top, clockwise), radius = cycle number (first
    // cycle inside, last outside); dot size and colour = activation in that bin.
    cycle() {
      const controls = element('div', { class: 'angle-chart-controls' });
      const box = chartBox('cycle-burst-chart', 620);
      const [wrap, control] = select('cycle-burst-muscle', '肌肉',
        [...new Map(cycles.map(row => [row.channel, row])).values()].map(row => [row.channel, name(row)]), value => draw(value));
      const saved = sessionStorage.getItem(storedMuscle);
      if (saved && [...control.options].some(option => option.value === saved)) control.value = saved;
      const card = element('section', { class: 'surface form-panel cycle-trend-section', 'aria-label': '逐圈發力點分布' });
      controls.append(wrap); card.append(box); root.append(controls, card);
      const LEVELS = [[0, 25, '#5470c6', '0–25%'], [25, 50, '#62b0ef', '25–50%'], [50, 75, '#2c9fb0', '50–75%'], [75, Infinity, '#6fcf7f', '≥75%']];
      function draw(channel) {
        sessionStorage.setItem(storedMuscle, channel);
        const rows = cycles.filter(row => row.channel === channel).sort((a, b) => a.cycle - b.cycle);
        for (const [id, metric, unit, color] of [
          ['cycle-rms-trend', 'rms_mv', 'mV', BLUE],
          ['cycle-mdf-trend', 'mdf_hz', 'Hz', RED],
        ]) {
          const node = document.getElementById(id);
          if (!node) continue;
          const trend = chart(node);
          const trendTitle = `${metric === 'rms_mv' ? 'RMS' : '肌肉訊號頻率'} 逐圈變化：${name(rows[0] || { channel })}`;
          trend.setOption({
            title: { text: trendTitle, left: 'center' },
            toolbox: toolbox(trend, trendTitle),
            tooltip: { trigger: 'axis', formatter: items => {
              const point = items[0];
              return `第 ${point.axisValue} 圈<br>${metric === 'rms_mv' ? 'RMS' : 'MDF'}：${fmt(point.value, metric === 'rms_mv' ? 3 : 1)} ${unit}`;
            } },
            grid: { left: 60, right: 32, top: 64, bottom: 55, containLabel: true },
            xAxis: { type: 'category', data: rows.map(row => row.cycle), name: '圈數', nameLocation: 'middle', nameGap: 30, axisLabel: { interval: 'auto' } },
            yAxis: { type: 'value', name: unit, min: 0 },
            series: [{ type: 'line', data: rows.map(row => finite(row[metric])), connectNulls: false,
              showSymbol: true, symbolSize: 7, lineStyle: { color, width: 2 }, itemStyle: { color } }],
          }, true);
        }
        // Every 20-ms sample of the cycle at its measured crank angle; older
        // reports without traces fall back to the 15° bins.
        const points = rows.flatMap(row => Array.isArray(row.trace_deg)
          ? row.trace_deg.map((angle, i) => [row.cycle, angle, finite(row.trace_pct[i])])
          : Array.from({ length: bins }, (_, k) => [row.cycle, (k + .5) * 360 / bins, finite(row[`bin_${k}`])]))
          .filter(point => point[2] != null);
        const traced = rows.some(row => Array.isArray(row.trace_deg));
        const first = rows[0]?.cycle ?? 1, last = rows[rows.length - 1]?.cycle ?? 1;
        const label = name(rows[0] || { location_zh: channel, channel_label: '' });
        const leg = sideName(rows[0]?.side);
        const instance = chart(box);
        instance.setOption({
          title: { text: `逐圈發力點分布：${label}`, subtext: `內圈 = 原影片第 ${first} 圈、外圈 = 第 ${last} 圈（第 1 圈起步不採用）；${traced ? '每 20 ms 一點，' : ''}點越大越綠 = 該角度的肌肉活化程度越高`, left: '46%', textAlign: 'center' },
          toolbox: toolbox(instance, `逐圈發力點分布 ${label}`),
          tooltip: { formatter: item => `第 ${item.value[0]} 圈・${traced ? `${Math.round(item.value[1])}°` : `${Math.round(item.value[1] - 180 / bins)}°–${Math.round(item.value[1] + 180 / bins)}°`}<br>活化 ${fmt(item.value[2], 1)}%` },
          visualMap: { type: 'piecewise', dimension: 2, right: 10, top: 'middle', orient: 'vertical',
            pieces: LEVELS.map(([min, max, color, text]) => ({ min, ...(max === Infinity ? {} : { max }), color, label: text })).reverse() },
          polar: { center: ['46%', '56%'], radius: ['6%', '72%'] },
          angleAxis: { type: 'value', min: 0, max: 360, interval: 45, startAngle: 90, clockwise: true,
            axisLabel: { formatter: value => value === 0 ? `0° ${leg}腳最高點` : value === 180 ? `180° ${leg}腳最低點` : `${value}°` } },
          radiusAxis: { type: 'value', min: first - .5, max: last + .5, axisLabel: { formatter: value => Number.isInteger(value) ? value : '' } },
          series: [{ type: 'scatter', coordinateSystem: 'polar', data: points,
            symbolSize: value => traced ? Math.max(1.5, Math.min(11, Math.sqrt(Math.max(value[2], 0)) * 1.1)) : Math.max(2, Math.min(18, Math.sqrt(Math.max(value[2], 0)) * 1.8)),
            large: false, progressive: 0, itemStyle: { opacity: traced ? .6 : .75 } }],
        }, true);
      }
      const trendSections = document.querySelector('#cycle-tab .cycle-trend-section');
      if (trendSections) trendSections.before(controls);
      draw(control.value);
    },

    cycle8() {
      const controls = element('div', { class: 'angle-chart-controls' });
      const box = chartBox('cycle-eight-chart');
      const centers = Array.from({ length: bins }, (_, index) => (index + .5) * 360 / bins);
      let phaseChoice = '';
      const draw = channel => {
          const entry = summary.find(row => row.channel === channel);
          const instance = chart(box);
          if (!entry) { instance.clear(); return; }
          const rows = cycles.filter(row => row.channel === entry.channel).sort((a, b) => a.cycle - b.cycle);
          const chosen = phaseChoice === '' ? ANGLES : [Number(phaseChoice)];
          const series = chosen.map(angle => {
            const columns = centers.flatMap((center, index) => circular(center, angle) <= HALF_WINDOW + 1e-9 ? [`bin_${index}`] : []);
            const values = rolling(rows.map(row => average(columns.map(column => finite(row[column])).filter(value => value != null))), 5);
            return { name: `${angle}°`, type: 'line', showSymbol: false,
              lineStyle: { width: 2, color: PHASE_COLORS[ANGLES.indexOf(angle)] }, data: values.map((value, index) => [index + 1, value]) };
          });
          const startCount = rows.filter(row => row.phase === 'start').length;
          const endIndex = rows.findIndex(row => row.phase === 'end');
          if (series.length) series[0].markArea = { silent: true, itemStyle: { color: '#1684d718' }, data: [
            ...(startCount ? [[{ xAxis: 1 }, { xAxis: startCount }]] : []),
            ...(endIndex >= 0 ? [[{ xAxis: endIndex + 1, itemStyle: { color: '#d1343818' } }, { xAxis: rows.length }]] : [])] };
          const title = `各踩踏角度逐圈變化：${name(entry)}`;
          instance.setOption({
            title: { text: title, left: 'center' }, toolbox: toolbox(instance, title),
            tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${Number(value).toFixed(2)}%` },
            legend: { type: 'scroll', top: 62 }, grid: { left: 55, right: 25, top: 103, bottom: 65, containLabel: true },
            xAxis: { type: 'value', min: 1, name: '踩踏圈數', nameLocation: 'middle', nameGap: 32 },
            yAxis: { type: 'value', min: 0, max: 105, name: '相對活化（%）' }, series,
          }, true);
      };
      const [wrap, control] = select('cycle-cycle8-muscle', '肌肉', summary.map(row => [row.channel, name(row)]), draw);
      const [phaseWrap] = select('cycle-cycle8-phase', '同側腳踩踏角度 °', [['', '全部 8 個'], ...ANGLES.map(value => [String(value), `${value}°（±${HALF_WINDOW}°）`])],
        value => { phaseChoice = value; draw(control.value); });
      controls.append(wrap, phaseWrap); root.append(controls, box); draw(control.value);
    },
  };
  (views[section] || views.muscle)();
})();
