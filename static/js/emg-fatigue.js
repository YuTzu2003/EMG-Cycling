// 疲勞趨勢：依肌肉與左右側畫出 RMS、訊號頻率（MDF）隨時間變化，並比較前後三分之一。版面由 session_detail.html 提供。
(() => {
  const root = document.querySelector('.emg-fatigue');
  if (!root) return;
  const { SIDES, finite, average, signed, rolling, toolbox } = window.EmgCharts;
  const data = JSON.parse(root.dataset.fatigue);
  const time = data.time_s;
  const PREFERRED = ['RF', 'VM', 'VL', 'BF', 'GAS', 'SOL', 'TA'];
  const isNumber = value => finite(value) != null;
  const median = values => {
    const sorted = values.filter(isNumber).sort((a, b) => a - b);
    if (!sorted.length) return null;
    const middle = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  };
  // 最小平方法斜率。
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

  const groups = new Map();
  data.channels.forEach(channel => {
    const key = channel.muscle || channel.channel;
    const group = groups.get(key) || { key, label: channel.label.replace(/^[左右]/, ''), channels: [] };
    group.channels.push(channel); groups.set(key, group);
  });
  const order = key => (PREFERRED.indexOf(key) < 0 ? 99 : PREFERRED.indexOf(key));
  const muscles = [...groups.values()].sort((a, b) => order(a.key) - order(b.key));

  const muscleControl = document.getElementById('emg-fatigue-muscle');
  const modeControl = document.getElementById('emg-fatigue-mode');
  muscles.forEach(group => muscleControl.add(new Option(group.label, group.key)));
  const [charts, changeCharts] = ['emg-fatigue', 'emg-change'].map(prefix =>
    ['rms', 'mdf'].map(kind => echarts.init(document.getElementById(`${prefix}-${kind}`))));
  if (window.ResizeObserver) new ResizeObserver(() => [...changeCharts, ...charts].forEach(chart => chart.resize())).observe(root);

  {
    const last = time[time.length - 1], third = last / 3;
    const early = index => time[index] <= third, late = index => time[index] >= last - third;
    root.querySelector('.emg-fatigue-window-note').textContent = `前段 = 前 1/3（0–${third.toFixed(1)} 秒），後段 = 後 1/3（${(last - third).toFixed(1)}–${last.toFixed(1)} 秒）；`
      + 'RMS 變化 = 後段平均 ÷ 前段平均 − 1；MDF 只取肌肉有出力的秒數（RMS 高於自身中位數）。';
    const change = (channel, kind) => {
      const threshold = median(channel.rms_mv);
      const values = kind === 'rms' ? channel.rms_mv : channel.mdf_hz;
      const pick = test => average(values.filter((value, index) => isNumber(value) && test(index)
        && (kind === 'rms' || (isNumber(channel.rms_mv[index]) && channel.rms_mv[index] > threshold))));
      const start = pick(early), end = pick(late);
      if (start == null || end == null) return null;
      return kind === 'rms' ? (start ? 100 * (end / start - 1) : null) : end - start;
    };
    const labels = muscles.map(group => group.label);
    [['rms', '各肌肉前後段 RMS 變化（%）', '%'], ['mdf', '各肌肉前後段 MDF 變化（Hz）', 'Hz']].forEach(([kind, title, unit], position) => {
      const chart = changeCharts[position];
      chart.setOption({
        title: { text: title, left: 'center' }, toolbox: toolbox(chart, title),
        tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${signed(value, 2)} ${unit}` },
        legend: { top: 34, left: 'center' }, grid: { left: 60, right: 20, top: 70, bottom: 70, containLabel: true },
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
  }

  const draw = () => {
    const group = groups.get(muscleControl.value);
    if (!group) return;
    const percent = modeControl.value === 'pct';
    [['rms', charts[0]], ['mdf', charts[1]]].forEach(([kind, chart]) => {
      const unit = kind === 'mdf' ? 'Hz' : percent ? '%' : 'mV';
      const digits = unit === 'mV' ? 3 : 2;
      const rates = [];
      const series = SIDES.flatMap(([side, label, color]) => group.channels.filter(channel => channel.side === side).map(channel => {
        let points;
        if (kind === 'rms') {
          let values = channel.rms_mv;
          if (percent) {
            const reference = average(values.filter((value, index) => isNumber(value) && time[index] <= 30));
            values = values.map(value => isNumber(value) && reference ? 100 * value / reference : null);
          }
          points = rolling(values, 9, 3).map((value, index) => [time[index], value]).filter(([, value]) => isNumber(value));
        } else {
          const threshold = median(channel.rms_mv);
          points = buckets(channel.mdf_hz.map((value, index) => [time[index], value])
            .filter(([, value], index) => isNumber(value) && isNumber(channel.rms_mv[index]) && channel.rms_mv[index] > threshold), 10);
        }
        const rate = slope(points);
        if (rate != null) rates.push(`${label} ${signed(rate * 60, digits)} ${unit}/min`);
        return {
          name: label, type: 'line', showSymbol: kind === 'mdf', symbolSize: 6,
          lineStyle: { color, width: 2 }, itemStyle: { color }, data: points
        };
      }));
      const title = kind === 'mdf' ? `疲勞變化（MDF 中位頻率）：${group.label}` : `疲勞變化（RMS 振幅）：${group.label}`;
      document.getElementById(`emg-fatigue-${kind}-rate`).textContent = rates.length ? `每分鐘變化率：${rates.join('、')}` : '';
      chart.setOption({
        title: { text: title, left: 'center' }, toolbox: toolbox(chart, title),
        tooltip: { trigger: 'axis', valueFormatter: value => value == null ? '—' : `${Number(value).toFixed(digits)} ${unit}` },
        legend: { top: 34, left: 'center' }, grid: { left: 65, right: 24, top: 72, bottom: 60, containLabel: true },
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
