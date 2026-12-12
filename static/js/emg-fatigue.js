/* 肌電分析 › 疲勞變化: EMG only (no video, no pedal).
 * Per-second RMS / MDF from the server; the teacher's DataLake method on top:
 * RMS smoothed over 9 units (min 3); MDF over units where the muscle is active
 * (RMS above its own median), averaged in 10-s buckets; fatigue rate =
 * regression slope × 60 per minute. Left blue, right orange.
 */
(() => {
  const root = document.querySelector('.emg-fatigue');
  if (!root || !window.echarts) return;
  const data = JSON.parse(root.dataset.fatigue);
  const time = data.time_s;
  const SIDES = [['L', '左腳', '#1684d7'], ['R', '右腳', '#d97706'], [null, '未分側', '#555']];
  const PREFERRED = ['RF', 'VM', 'VL', 'BF', 'GAS', 'SOL', 'TA'];
  const finite = value => value !== null && Number.isFinite(Number(value));
  const average = values => values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
  const signed = (value, digits) => `${value >= 0 ? '+' : ''}${value.toFixed(digits)}`;
  const median = values => {
    const sorted = values.filter(finite).sort((a, b) => a - b);
    if (!sorted.length) return null;
    const middle = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  };
  const rolling = (values, span, minimum) => values.map((_, index) => {
    const valid = values.slice(Math.max(0, index - Math.floor(span / 2)), index + Math.ceil(span / 2)).filter(finite);
    return valid.length >= minimum ? average(valid) : null;
  });
  const slope = points => {
    if (points.length < 3) return null;
    const n = points.length, sx = points.reduce((s, [x]) => s + x, 0), sy = points.reduce((s, [, y]) => s + y, 0);
    const sxy = points.reduce((s, [x, y]) => s + x * y, 0), sxx = points.reduce((s, [x]) => s + x * x, 0);
    const denominator = n * sxx - sx * sx;
    return denominator ? (n * sxy - sx * sy) / denominator : null;
  };
  const buckets = (points, size) => {
    const groups = new Map();
    points.forEach(([x, y]) => {
      const key = Math.floor(x / size);
      const group = groups.get(key) || [[], []];
      group[0].push(x); group[1].push(y); groups.set(key, group);
    });
    return [...groups.entries()].sort((a, b) => a[0] - b[0]).map(([, [xs, ys]]) => [average(xs), average(ys)]);
  };

  // One entry per muscle (left + right together); unknown muscles stand alone.
  const groups = new Map();
  data.channels.forEach(channel => {
    const key = channel.muscle || channel.channel;
    const group = groups.get(key) || { key, label: channel.label.replace(/^[左右]/, ''), channels: [] };
    if (channel.muscle) group.label = channel.label.replace(/^[左右]/, '');
    group.channels.push(channel); groups.set(key, group);
  });
  const order = key => (PREFERRED.indexOf(key) < 0 ? 99 : PREFERRED.indexOf(key));
  const muscles = [...groups.values()].sort((a, b) => order(a.key) - order(b.key));

  const controls = document.createElement('div');
  controls.className = 'angle-chart-controls';
  const select = (id, label, options) => {
    const wrap = document.createElement('label');
    wrap.textContent = `${label} `;
    const control = document.createElement('select');
    control.id = id; control.className = 'form-select form-select-sm';
    options.forEach(([value, text]) => control.add(new Option(text, value)));
    wrap.append(control); controls.append(wrap);
    return control;
  };
  const muscleControl = select('emg-fatigue-muscle', '肌肉', muscles.map(group => [group.key, group.label]));
  const modeControl = select('emg-fatigue-mode', 'RMS 單位', [['mv', 'mV（原始振幅）'], ['pct', '%（相對開始 30 秒）']]);
  const boxes = ['rms', 'mdf'].map(name => {
    const node = document.createElement('div');
    node.id = `emg-fatigue-${name}`; node.className = 'qt-chart emg-fatigue-timeline-chart';
    return node;
  });
  const rateNotes = boxes.map(() => {
    const note = document.createElement('div');
    note.className = 'emg-fatigue-rate-note';
    note.setAttribute('aria-live', 'polite');
    return note;
  });
  const timelinePanels = boxes.map((chart, index) => {
    const panel = document.createElement('div');
    panel.className = 'emg-fatigue-timeline-panel';
    panel.append(chart, rateNotes[index]);
    return panel;
  });
  // 前後段變化: first third vs last third of the recording, every muscle, L/R.
  const changeRow = document.createElement('div');
  changeRow.className = 'row g-3';
  const changeBoxes = ['rms', 'mdf'].map(name => {
    const column = document.createElement('div'); column.className = 'col-xxl-6';
    const node = document.createElement('div');
    node.id = `emg-change-${name}`; node.className = 'qt-chart emg-fatigue-change-chart';
    column.append(node); changeRow.append(column);
    return node;
  });
  const windowNote = document.createElement('p');
  windowNote.className = 'emg-fatigue-window-note';
  const group = (title, className, ...children) => {
    const section = document.createElement('section');
    section.className = className;
    const header = document.createElement('header');
    header.className = 'emg-fatigue-card-header';
    const heading = document.createElement('h4');
    heading.textContent = title;
    header.append(heading);
    section.append(header, ...children);
    return section;
  };
  const timeline = group('疲勞趨勢', 'surface analysis-chart-card emg-fatigue-timeline', ...timelinePanels);
  const comparison = group('前後段肌肉變化', 'surface analysis-chart-card emg-fatigue-comparison', windowNote, changeRow);
  timeline.querySelector('.emg-fatigue-card-header').append(controls);
  root.replaceChildren(timeline, comparison);
  const changeCharts = changeBoxes.map(node => echarts.init(node));
  const charts = boxes.map(node => echarts.init(node));
  if (window.ResizeObserver) new ResizeObserver(() => [...changeCharts, ...charts].forEach(chart => chart.resize())).observe(root);

  (() => {
    const last = time[time.length - 1], third = last / 3;
    const early = index => time[index] <= third, late = index => time[index] >= last - third;
    windowNote.textContent = `前段 = 前 1/3（0–${third.toFixed(1)} 秒），後段 = 後 1/3（${(last - third).toFixed(1)}–${last.toFixed(1)} 秒）；`
      + 'RMS 變化 = 後段平均 ÷ 前段平均 − 1；MDF 只取肌肉有出力的秒數（RMS 高於自身中位數）。';
    const change = (channel, kind) => {
      const threshold = median(channel.rms_mv);
      const values = kind === 'rms' ? channel.rms_mv : channel.mdf_hz;
      const pick = test => average(values.filter((value, index) => finite(value) && test(index)
        && (kind === 'rms' || (finite(channel.rms_mv[index]) && channel.rms_mv[index] > threshold))));
      const start = pick(early), end = pick(late);
      if (start == null || end == null) return null;
      return kind === 'rms' ? (start ? 100 * (end / start - 1) : null) : end - start;
    };
    const labels = muscles.map(group => group.label);
    [['rms', '各肌肉前後段 RMS 變化（%）', '%'], ['mdf', '各肌肉訊號頻率前後段變化（Hz）', 'Hz']].forEach(([kind, title, unit], position) => {
      const chart = changeCharts[position];
      chart.setOption({
        title: { text: title, left: 'center' }, toolbox: window.EmgCharts?.toolbox(chart, title) || {},
        tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${signed(value, 2)} ${unit}` },
        legend: { top: 34 }, grid: { left: 60, right: 20, top: 70, bottom: 70, containLabel: true },
        xAxis: { type: 'category', data: labels, axisLabel: { interval: 0 } },
        yAxis: { type: 'value', name: unit, scale: true },
        series: SIDES.filter(([side]) => data.channels.some(channel => channel.side === side)).map(([side, label, color]) => ({
          name: label, type: 'bar', barMaxWidth: 34, itemStyle: { color },
          label: { show: true, position: 'outside', formatter: item => item.value == null ? '' : `${signed(item.value, 2)}${unit}` },
          data: muscles.map(group => {
            const channel = group.channels.find(item => item.side === side);
            const value = channel ? change(channel, kind) : null;
            return value == null || !Number.isFinite(value) ? null : value;
          }),
        })),
      }, true);
    });
  })();

  const draw = () => {
    const group = groups.get(muscleControl.value);
    if (!group) return;
    const percent = modeControl.value === 'pct';
    [['rms', charts[0]], ['mdf', charts[1]]].forEach(([kind, chart], position) => {
      const unit = kind === 'mdf' ? 'Hz' : percent ? '%' : 'mV';
      const digits = unit === 'mV' ? 3 : 2;
      const rates = [];
      const series = SIDES.flatMap(([side, label, color]) => group.channels.filter(channel => channel.side === side).map(channel => {
        let points;
        if (kind === 'rms') {
          let values = channel.rms_mv;
          if (percent) {
            const reference = average(values.filter((value, index) => finite(value) && time[index] <= 30));
            values = values.map(value => finite(value) && reference ? 100 * value / reference : null);
          }
          points = rolling(values, 9, 3).map((value, index) => [time[index], value]).filter(([, value]) => finite(value));
        } else {
          const threshold = median(channel.rms_mv);
          points = buckets(channel.mdf_hz.map((value, index) => [time[index], value])
            .filter(([, value], index) => finite(value) && finite(channel.rms_mv[index]) && channel.rms_mv[index] > threshold), 10);
        }
        const rate = slope(points);
        if (rate != null) rates.push(`${label} ${signed(rate * 60, digits)} ${unit}/min`);
        return {
          name: label, type: 'line', showSymbol: kind === 'mdf', symbolSize: 6,
          lineStyle: { color, width: 2 }, itemStyle: { color }, data: points
        };
      }));
      const title = kind === 'mdf' ? `肌肉訊號頻率隨時間變化：${group.label}` : `疲勞變化（RMS 振幅）：${group.label}`;
      rateNotes[position].textContent = rates.length ? `每分鐘變化率：${rates.join('、')}` : '';
      chart.setOption({
        title: { text: title, left: 'center' }, toolbox: window.EmgCharts?.toolbox(chart, title) || {},
        tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${Number(value).toFixed(digits)} ${unit}` },
        legend: { top: 34 }, grid: { left: 65, right: 24, top: 72, bottom: 60, containLabel: true },
        xAxis: { type: 'value', name: '收集時間（s）', min: 0, nameLocation: 'middle', nameGap: 32 },
        yAxis: { type: 'value', name: unit, scale: true },
        series,
      }, true);
    });
  };
  muscleControl.addEventListener('change', draw);
  modeControl.addEventListener('change', draw);
  draw();
})();
