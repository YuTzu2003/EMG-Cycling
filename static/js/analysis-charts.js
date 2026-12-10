(() => {
  const palette = [
    '#1684d7', '#e95f54', '#7e57c2', '#00897b', '#f39c12', '#5c6bc0', '#43a047', '#c2185b',
    '#00a6a6', '#d1495b', '#725ac1', '#6b8e23', '#d97706', '#0077b6', '#9d4edd', '#e76f51',
  ];
  const chartToolbox = (chart, title) => ({
    show: true, right: 12, top: 8, itemSize: 16, itemGap: 12,
    feature: {
      dataView: { show: true, readOnly: true, title: '預覽圖表資料', lang: ['圖表資料', '關閉', '重新整理'] },
      myDownloadCsv: {
        show: true, title: '下載圖表資料 CSV',
        icon: 'path://M5 20h14v-2H5v2zM19 9h-4V3H9v6H5l7 7 7-7z',
        onclick: () => {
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
          const csvCell = value => {
            const text = String(value ?? '');
            const safe = typeof value === 'string' && /^[\s]*[=+\-@]/.test(text) ? `'${text}` : text;
            return `"${safe.replaceAll('"', '""')}"`;
          };
          const csv = '\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n');
          const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
          const link = document.createElement('a');
          link.href = url;
          link.download = `${title.replace(/[\\/:*?"<>|]/g, '_')}.csv`;
          document.body.append(link);
          link.click();
          link.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        },
      },
      saveAsImage: { show: true, title: '下載圖表圖片', name: title.replace(/[\\/:*?"<>|]/g, '_'), pixelRatio: 2 },
    },
  });
  const bindResize = (chart) => {
    window.addEventListener('resize', () => chart.resize(), { passive: true });
    document.addEventListener('shown.bs.tab', () => chart.resize());
    // A report panel can change width without a browser resize (responsive
    // grid, modal close, or the in-place angle-tab transition).
    if (window.ResizeObserver) {
      const observer = new ResizeObserver(() => chart.resize());
      observer.observe(chart.getDom());
    }
    requestAnimationFrame(() => chart.resize());
  };
  const base = (title, chart) => ({
    title: { text: title, left: 'center' },
    tooltip: { trigger: 'axis' },
    legend: { type: 'scroll', top: 42 },
    toolbox: chartToolbox(chart, title),
    grid: { left: 56, right: 24, top: 82, bottom: 78 },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0, filterMode: 'none', moveOnMouseMove: true, zoomOnMouseWheel: true },
      { type: 'slider', xAxisIndex: 0, height: 16, bottom: 16, filterMode: 'none' },
    ],
    backgroundColor: 'transparent',
  });

  window.EmgCharts = {
    toolbox: chartToolbox,
    timeSeries(id, series) {
      const element = document.getElementById(id);
      if (!element || !window.echarts || !series?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
      const option = base('EMG RMS 時序', chart);
      option.xAxis = { type: 'value', name: '秒', nameLocation: 'middle', nameGap: 30 };
      option.yAxis = { type: 'value', name: 'mV' };
      option.series = series.map((item, index) => ({
        name: item.name, type: 'line', showSymbol: false, smooth: true,
        lineStyle: { width: 2, color: palette[index % palette.length] }, data: item.data,
      }));
      chart.setOption(option);
      bindResize(chart);
    },
    telemetry(id, series, title, unit) {
      const element = document.getElementById(id);
      if (!element || !window.echarts || !series?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
      const option = base(title, chart);
      option.xAxis = { type: 'value', name: '秒', nameLocation: 'middle', nameGap: 30 };
      option.yAxis = { type: 'value', name: unit };
      option.series = series.map((item, index) => ({
        name: item.name, type: 'line', showSymbol: false, smooth: true,
        lineStyle: { width: 2, color: palette[index % palette.length] }, data: item.data,
      }));
      chart.setOption(option);
      bindResize(chart);
    },
    pedalSeries(id, series, unit, average, maximum, color, scatter = false) {
      const element = document.getElementById(id);
      if (!element || !window.echarts || !series?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
      const title = scatter ? '左右平衡 Left / Right Balance' : unit === 'W' ? '功率 Power' : '踏頻 Cadence';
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
        lineStyle: { width: 2, color: scatter ? (index ? '#1684d7' : '#43a047') : color },
        itemStyle: { color: scatter ? (index ? '#1684d7' : '#43a047') : color },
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
      bindResize(chart);
    },
    bars(id, rows, title, field) {
      const element = document.getElementById(id);
      if (!element || !window.echarts || !rows?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
      const option = base(title, chart);
      delete option.legend;
      option.toolbox = chartToolbox(chart, title);
      option.dataZoom = [{ type: 'inside', xAxisIndex: 0, filterMode: 'none' }];
      option.tooltip = { trigger: 'item', formatter: item => `${rows[item.dataIndex].label}<br>${title}：${Number(item.value).toFixed(3)} mV` };
      option.grid = { left: 48, right: 24, top: 64, bottom: 60, containLabel: true };
      option.xAxis = { type: 'category', data: rows.map(row => String(row.label).split(' ')[0]), axisLabel: { interval: 0, rotate: 0, margin: 10 } };
      option.yAxis = { type: 'value', name: 'RMS（mV）', min: 0 };
      option.series = [{
        name: title, type: 'bar', barMaxWidth: 48, itemStyle: { color: palette[0] },
        data: rows.map((row, index) => ({ value: row[field], itemStyle: { color: palette[index % palette.length] } }))
      }];
      chart.setOption(option);
      bindResize(chart);
    },
    selectableEnvelope(id, selectId, envelopes) {
      const element = document.getElementById(id);
      const select = document.getElementById(selectId);
      if (!element || !select || !window.echarts || !envelopes?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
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
        // Keep both slider handles inside the recorded time span.  Users can
        // drag either handle to resize the visible time range, or drag the
        // selected region to pan it.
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
        const series = [];
        const hasRaw = Array.isArray(item.raw) && item.raw.length;
        if (hasRaw) {
          series.push({
            name: '原始波形', type: 'line', showSymbol: false, smooth: false,
            sampling: 'lttb', z: 1, silent: true,
            // itemStyle supplies the legend icon colour; lineStyle supplies
            // the plotted waveform colour.
            itemStyle: { color: '#525862' },
            lineStyle: { width: 0.8, color: '#525862', opacity: 0.72 },
            data: item.raw,
          });
        }
        series.push({
          name: 'RMS 包絡', type: 'line', showSymbol: false, smooth: false, z: 3,
          lineStyle: { width: 2, color: '#d13438' }, itemStyle: { color: '#d13438' }, data: item.data,
        });
        option.series = series;
        option.legend = hasRaw
          ? { show: true, top: 40, left: 'center', data: ['原始波形', 'RMS 包絡'] }
          : undefined;
        if (!hasRaw) delete option.legend;
        chart.setOption(option, true);
      };
      select.addEventListener('change', draw);
      draw();
      bindResize(chart);
    },
    angleProfiles(id, selectId, profiles) {
      const element = document.getElementById(id);
      const select = document.getElementById(selectId);
      if (!element || !select || !window.echarts || !profiles?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
      const draw = () => {
        const item = profiles.find(value => value.slot === select.value) || profiles[0];
        const option = base('肌肉角度曲線', chart);
        option.legend = { show: true, top: 48, left: 'center' };
        option.grid = { left: 56, right: 24, top: 84, bottom: 78 };
        option.xAxis = { type: 'value', name: '踩踏角度（°）', min: 0, max: 360, nameLocation: 'middle', nameGap: 30 };
        option.yAxis = { type: 'value', name: 'RMS mV' };
        option.series = [
          {
            name: '前段', type: 'line', smooth: true, showSymbol: false,
            lineStyle: { width: 2, color: '#1684d7' }, data: item.early
          },
          {
            name: '後段', type: 'line', smooth: true, showSymbol: false,
            lineStyle: { width: 2, color: '#d13438' }, data: item.late
          },
        ];
        chart.setOption(option, true);
      };
      select.addEventListener('change', draw);
      draw();
      bindResize(chart);
    },
    comparison(id, rows) {
      const element = document.getElementById(id);
      if (!element || !window.echarts || !rows?.length) return;
      const chart = echarts.init(element, null, { renderer: 'canvas' });
      const option = base('兩次測試 RMS 中位數比較', chart);
      option.xAxis = { type: 'category', data: rows.map(row => row.label), axisLabel: { rotate: 35 } };
      option.yAxis = { type: 'value', name: 'mV' };
      option.series = [
        { name: '量測 A', type: 'bar', itemStyle: { color: palette[0] }, data: rows.map(row => row.first) },
        { name: '量測 B', type: 'bar', itemStyle: { color: palette[1] }, data: rows.map(row => row.second) },
      ];
      chart.setOption(option);
      bindResize(chart);
    },
  };
})();
