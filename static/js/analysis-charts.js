(() => {
  const palette = [
    '#009c8d', '#e95f54', '#d13438', '#00897b', '#f39c12', '#5c6bc0', '#43a047', '#c2185b',
    '#00a6a6', '#d1495b', '#d13438', '#6b8e23', '#d97706', '#0077b6', '#d13438', '#e76f51',
  ];
  const SIDES = [['L', '左腳', '#009c8d'], ['R', '右腳', '#d97706'], [null, '未分側', '#555']];
  const finite = value => value !== null && Number.isFinite(Number(value)) ? Number(value) : null;
  const average = values => values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
  const signed = (value, digits = 2) => finite(value) == null ? '—' : `${value >= 0 ? '+' : ''}${Number(value).toFixed(digits)}`;
  // 置中移動平均；視窗內有效點少於 minimum 時留空。
  const rolling = (values, span, minimum = 1) => values.map((_, index) => {
    const valid = values.slice(Math.max(0, index - Math.floor(span / 2)), index + Math.ceil(span / 2))
      .filter(value => finite(value) != null);
    return valid.length >= minimum ? average(valid) : null;
  });
  const safeName = title => title.replace(/[\\/:*?"<>|]/g, '_');

  const downloadCsv = (chart, title) => {
    const option = chart.getOption();
    const xAxis = option.xAxis?.[0]?.data || [];
    const yAxis = option.yAxis?.[0]?.data || [];
    const rows = [['系列', 'X／角度', 'Y／肌肉', '數值']];
    (option.series || []).forEach((series) => {
      (series.data || []).forEach((point, index) => {
        const value = point && typeof point === 'object' && !Array.isArray(point) && 'value' in point ? point.value : point;
        let x = xAxis[index] ?? index + 1;
        let y = '';
        let number = value;
        if (Array.isArray(value)) {
          if (series.coordinateSystem === 'polar') {
            [number, x] = value;
          } else if (series.type === 'heatmap') {
            x = xAxis[value[0]] ?? value[0];
            y = yAxis[value[1]] ?? value[1];
            number = value[2];
          } else {
            [x, number] = value;
          }
        }
        rows.push([series.name || title, x, y, number ?? '']);
      });
    });
    // 以 = + - @ 開頭的文字加上單引號，避免 Excel 當成公式執行。
    const csvCell = value => {
      const text = String(value ?? '');
      const safe = typeof value === 'string' && /^[\s]*[=+\-@]/.test(text) ? `'${text}` : text;
      return `"${safe.replaceAll('"', '""')}"`;
    };
    const csv = '\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `${safeName(title)}.csv`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const chartToolbox = (chart, title) => ({
    show: true, right: 12, top: 8, itemSize: 16, itemGap: 12,
    feature: {
      dataView: { show: true, readOnly: true, title: '預覽圖表資料', lang: ['圖表資料', '關閉', '重新整理'] },
      myDownloadCsv: {
        show: true, title: '下載圖表資料 CSV',
        icon: 'path://M5 20h14v-2H5v2zM19 9h-4V3H9v6H5l7 7 7-7z',
        onclick: () => downloadCsv(chart, title),
      },
      saveAsImage: { show: true, title: '下載圖表圖片', name: safeName(title), pixelRatio: 2 },
    },
  });
  // 建立圖表並跟著容器大小縮放；找不到容器或沒有資料時不建立。
  const create = (id, rows) => {
    const element = document.getElementById(id);
    if (!element || !rows?.length) return null;
    const chart = echarts.init(element);
    if (window.ResizeObserver) new ResizeObserver(() => chart.resize()).observe(element);
    else window.addEventListener('resize', () => chart.resize(), { passive: true });
    return chart;
  };
  const base = (title, chart) => ({
    title: { text: title, left: 'center' },
    tooltip: { trigger: 'axis' },
    legend: { type: 'scroll', top: 42, left: 'center' },
    toolbox: chartToolbox(chart, title),
    grid: { left: 56, right: 24, top: 82, bottom: 78 },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0, filterMode: 'none', moveOnMouseMove: true, zoomOnMouseWheel: true },
      { type: 'slider', xAxisIndex: 0, height: 16, bottom: 16, filterMode: 'none' },
    ],
    backgroundColor: 'transparent',
  });

  const charts = {
    pedalSeries(id, series, unit, average, maximum, color, scatter = false) {
      const chart = create(id, series);
      if (!chart) return;
      const title = scatter ? '左右踩踏平衡' : unit === 'W' ? '踩踏功率' : '踩踏頻率';
      const option = base(title, chart);
      option.legend = { show: scatter, top: 58, left: 'center' };
      option.grid = { left: 64, right: 28, top: scatter ? 102 : 82, bottom: 68, containLabel: true };
      option.xAxis = { type: 'value', name: '時間（s）', nameLocation: 'middle', nameGap: 32 };
      option.yAxis = {
        type: 'value', name: unit === '%' ? '平衡（%）' : unit === 'W' ? '功率（W）' : '踏頻（rpm）', min: unit === '%' ? 0 : undefined,
        max: unit === '%' ? 100 : undefined
      };
      option.series = series.map((item, index) => ({
        name: scatter ? (index ? '右' : '左') : item.name,
        type: scatter ? 'scatter' : 'line',
        showSymbol: scatter,
        symbolSize: scatter ? 5 : 0,
        smooth: !scatter,
        connectNulls: false,
        lineStyle: { width: 2, color: scatter ? (index ? '#009c8d' : '#43a047') : color },
        itemStyle: { color: scatter ? (index ? '#009c8d' : '#43a047') : color },
        areaStyle: scatter ? undefined : { color: `${color}40` },
        markLine: !scatter && (average != null || maximum != null) ? {
          symbol: 'none', label: { color: '#6e6e73' }, data: [
            ...(average == null ? [] : [{ name: '平均', yAxis: average, lineStyle: { type: 'dashed', color: '#6e6e73' } }]),
            ...(maximum == null ? [] : [{ name: '最大', yAxis: maximum, lineStyle: { type: 'dotted', color } }]),
          ],
        } : undefined,
        data: item.data,
      }));
      chart.setOption(option);
    },
    bars(id, rows, title, field) {
      const chart = create(id, rows);
      if (!chart) return;
      const option = base(title, chart);
      delete option.legend;
      option.dataZoom = [{ type: 'inside', xAxisIndex: 0, filterMode: 'none' }];
      option.tooltip = { trigger: 'item', formatter: item => `${rows[item.dataIndex].label}<br>${title}：${Number(item.value).toFixed(3)} mV` };
      option.grid = { left: 48, right: 24, top: 64, bottom: 60, containLabel: true };
      option.xAxis = { type: 'category', data: rows.map(row => row.label), axisLabel: { interval: 0, rotate: 35, margin: 10 } };
      option.yAxis = { type: 'value', name: 'RMS（mV）', min: 0 };
      option.series = [{
        name: title, type: 'bar', barMaxWidth: 48, itemStyle: { color: palette[0] },
        data: rows.map((row, index) => ({ value: row[field], itemStyle: { color: palette[index % palette.length] } }))
      }];
      chart.setOption(option);
    },
    selectableEnvelope(id, selectId, envelopes) {
      const chart = create(id, envelopes);
      if (!chart) return;
      const select = document.getElementById(selectId);
      const draw = () => {
        const item = envelopes.find(value => value.slot === select.value) || envelopes[0];
        const option = base('肌肉原始波形與 RMS 峰值包絡', chart);
        option.toolbox = chartToolbox(chart, `EMG RMS Peak ${item.label}`);
        option.grid = { left: 55, right: 26, top: 70, bottom: 68, containLabel: true };
        const pointTimes = [...(item.raw || []), ...(item.data || [])]
          .map(point => Number(point?.[0]))
          .filter(Number.isFinite);
        const lastPointS = pointTimes.length ? Math.max(...pointTimes) : 0;
        const durationS = Number(item.duration_s);
        const maxTimeS = Number.isFinite(durationS) && durationS > 0 ? durationS : lastPointS;
        option.xAxis = {
          type: 'value', min: 0, max: maxTimeS || undefined,
          name: '騎乘時間（s）', nameLocation: 'middle', nameGap: 32,
        };
        option.dataZoom = [
          { type: 'inside', xAxisIndex: 0, filterMode: 'none', moveOnMouseMove: true, zoomOnMouseWheel: true,
            startValue: 0, endValue: maxTimeS || undefined },
          { type: 'slider', xAxisIndex: 0, height: 16, bottom: 16, filterMode: 'none',
            startValue: 0, endValue: maxTimeS || undefined,
            labelFormatter: value => `${Number(value).toFixed(1)} s` },
        ];
        option.yAxis = { type: 'value', name: '振幅／RMS（mV）' };
        const hasRaw = item.raw?.length > 0;
        option.series = [
          ...(hasRaw ? [{
            name: '原始波形', type: 'line', showSymbol: false, smooth: false,
            sampling: 'lttb', z: 1, silent: true,
            itemStyle: { color: '#525862' },
            lineStyle: { width: 0.8, color: '#525862', opacity: 0.72 },
            data: item.raw,
          }] : []),
          {
          name: 'RMS 包絡', type: 'line', showSymbol: false, smooth: false, z: 3,
          lineStyle: { width: 2, color: '#d13438' }, itemStyle: { color: '#d13438' }, data: item.data,
          },
        ];
        option.legend = { show: hasRaw, top: 40, left: 'center' };
        chart.setOption(option, true);
      };
      select.addEventListener('change', draw);
      draw();
    },
    comparison(id, rows) {
      const chart = create(id, rows);
      if (!chart) return;
      const option = base('兩次測試 RMS 中位數比較', chart);
      option.xAxis = { type: 'category', data: rows.map(row => row.label), axisLabel: { rotate: 35 } };
      option.yAxis = { type: 'value', name: 'mV' };
      option.series = [
        { name: '量測 A', type: 'bar', itemStyle: { color: palette[0] }, data: rows.map(row => row.first) },
        { name: '量測 B', type: 'bar', itemStyle: { color: palette[1] }, data: rows.map(row => row.second) },
      ];
      chart.setOption(option);
    },
    // 兩次測試每圈重複的變化；沒有資料的那一次不畫。
    stabilityCycle({ id, title, unit, series, axis }) {
      const chart = create(id, series);
      if (!chart) return;
      const option = base(title, chart);
      option.dataZoom = [];
      option.grid = { left: 58, right: 24, top: 82, bottom: 48, containLabel: true };
      option.xAxis = { type: 'value', min: 0, max: 360, interval: 90, name: axis || '踩踏角度（°，0° = 右腳最高點）', nameLocation: 'middle', nameGap: 30 };
      option.yAxis = { type: 'value', name: unit, nameLocation: 'middle', nameGap: 40 };
      option.series = series.flatMap((data, index) => data ? [{ name: `量測 ${'AB'[index]}`, type: 'line', data,
        showSymbol: false, lineStyle: { width: 2, color: palette[index] }, itemStyle: { color: palette[index] } }] : []);
      chart.setOption(option);
    },
  };
  const BODY_COLORS = ['#009c8d', '#d97706', '#d13438'];      // 身體穩定度：頭部、肩部、髖部
  window.EmgCharts = { toolbox: chartToolbox, SIDES, BODY_COLORS, finite, average, signed, rolling };

  // 圖表資料放在本檔之後的 <script type="application/json">，等頁面讀完再畫。
  document.addEventListener('DOMContentLoaded', () => {
    const read = id => JSON.parse(document.getElementById(id)?.textContent || 'null');
    const session = read('session-chart-data');
    if (session) {
      const color = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
      charts.bars('emg-average-chart', session.emg_bars, '各肌肉 RMS 平均值', 'mean');
      charts.bars('emg-peak-chart', session.emg_bars, '各肌肉 RMS Peak 值', 'peak');
      charts.selectableEnvelope('emg-envelope-chart', 'envelope-muscle', session.emg_envelopes);
      charts.pedalSeries('pedal-power-chart', session.pedal_power_series, 'W', session.average_power_w, session.maximum_power_w, color('--chart-power'));
      charts.pedalSeries('pedal-cadence-chart', session.pedal_cadence_series, 'rpm', session.average_cadence_rpm, session.maximum_cadence_rpm, color('--chart-cadence'));
      charts.pedalSeries('pedal-balance-chart', session.pedal_balance_series, '%', null, null, color('--chart-balance'), true);
    }
    charts.comparison('comparison-rms-chart', read('comparison-chart-data'));
    read('stability-chart-data')?.forEach(charts.stabilityCycle);
    read('angle-chart-data')?.forEach(charts.stabilityCycle);
  });
})();
