/* 連續踏板＋EMG (teacher's DataLake method).
 *
 * cadence: cadence seen by each stream on the shared clock (DataLake
 *          sync_curves); matching wiggles are the evidence the clocks agree.
 * overlay: power, cadence and the chosen muscles' RMS on one time axis.
 */
(() => {
  const source = document.getElementById('continuous-data');
  if (!source || !window.echarts) return;
  const data = JSON.parse(source.textContent);
  const BLUE = '#1684d7', GREEN = '#1f9d6b', GREY = '#7b8794', ORANGE = '#e8833a';
  const MUSCLE_COLORS = ['#d13438', '#7e57c2', '#00897b', '#c2185b', '#5c6bc0', '#f39c12', '#43a047', '#8d6e63',
    '#26a69a', '#ab47bc', '#ef5350', '#29b6f6'];
  const toolbox = (instance, title) => window.EmgCharts?.toolbox(instance, title) || {};
  const resizer = window.ResizeObserver
    ? new ResizeObserver(entries => entries.forEach(entry => echarts.getInstanceByDom(entry.target)?.resize())) : null;
  const make = (host, height) => {
    const box = document.createElement('div');
    box.className = 'qt-chart'; box.style.height = `${height}px`;
    host.append(box);
    const instance = echarts.init(box); resizer?.observe(box);
    return instance;
  };
  const pairs = (t, values) => (values || []).map((value, i) => [t[i], value]);
  const zoom = [{ type: 'inside', xAxisIndex: 0, filterMode: 'none' },
    { type: 'slider', xAxisIndex: 0, height: 16, bottom: 12, filterMode: 'none' }];

  const cadenceHost = document.querySelector('.continuous-charts[data-chart="cadence"]');
  if (cadenceHost) {
    const style = { emg: [BLUE, 'EMG'], pedal: [ORANGE, '踏板（功率計）'], video: [GREEN, '影片'] };
    const series = Object.entries(style).filter(([key]) => data.curves[key]?.t?.length).map(([key, [color, label]]) => ({
      name: label, type: 'line', showSymbol: false, lineStyle: { width: 1.6, color }, itemStyle: { color },
      data: pairs(data.curves[key].t, data.curves[key].cadence_rpm),
    }));
    if (series.length) {
      const all = series.flatMap(item => item.data.map(point => point[1])).filter(Number.isFinite).sort((a, b) => a - b);
      const mid = all.length ? all[Math.floor(all.length / 2)] : 60;
      const instance = make(cadenceHost, 320);
      instance.setOption({
        title: { text: '各資料來源看到的踏頻（共用時鐘）', subtext: '三條線的起伏對得上，代表時間對齊正確', left: 'center' },
        toolbox: toolbox(instance, '各資料來源踏頻'), tooltip: { trigger: 'axis', valueFormatter: v => v == null ? '—' : `${v.toFixed(1)} rpm` },
        legend: { top: 50 }, grid: { left: 60, right: 30, top: 86, bottom: 56, containLabel: true },
        xAxis: { type: 'value', name: '時間（s）', nameLocation: 'middle', nameGap: 28, min: data.t[0], max: data.t.at(-1) },
        yAxis: { type: 'value', name: '踏頻（rpm）', min: Math.floor(mid - 10), max: Math.ceil(mid + 10) },
        dataZoom: zoom, series,
      });
    }
  }

  const overlayHost = document.querySelector('.continuous-charts[data-chart="overlay"]');
  if (overlayHost) {
    const channels = data.channels.filter(ch => ch.rms_mv.some(Number.isFinite));
    // Default: the vastus lateralis of each leg, else the first two channels.
    const defaults = channels.filter(ch => /Vastus_lateralis/i.test(ch.channel)).map(ch => ch.label);
    const shown = new Set(defaults.length ? defaults : channels.slice(0, 2).map(ch => ch.label));
    const series = [];
    if (data.power_w) series.push({ name: '功率（W）', type: 'line', yAxisIndex: 0, showSymbol: false,
      lineStyle: { width: 1, color: GREEN }, itemStyle: { color: GREEN }, areaStyle: { color: GREEN, opacity: .12 },
      data: pairs(data.t, data.power_w) });
    if (data.cadence_rpm) series.push({ name: '踏頻（rpm）', type: 'line', yAxisIndex: 2, showSymbol: false,
      lineStyle: { width: 1.4, color: GREY, type: 'dashed' }, itemStyle: { color: GREY }, data: pairs(data.t, data.cadence_rpm) });
    channels.forEach((ch, i) => series.push({ name: ch.label, type: 'line', yAxisIndex: 1, showSymbol: false, sampling: 'lttb',
      lineStyle: { width: 1.3, color: MUSCLE_COLORS[i % MUSCLE_COLORS.length] }, itemStyle: { color: MUSCLE_COLORS[i % MUSCLE_COLORS.length] },
      data: pairs(data.t, ch.rms_mv) }));
    const selected = Object.fromEntries(channels.map(ch => [ch.label, shown.has(ch.label)]));
    // Axes only for what is drawn: left = power (if any), right = EMG, outer right = cadence.
    const yAxis = [];
    const axisFor = key => yAxis.findIndex(axis => axis.key === key);
    if (data.power_w) yAxis.push({ key: 'power', type: 'value', name: '功率（W）', min: 0, position: 'left',
      nameTextStyle: { align: 'left' }, axisLine: { show: true, lineStyle: { color: GREEN } } });
    yAxis.push({ key: 'emg', type: 'value', name: 'EMG RMS（mV）', min: 0, position: data.power_w ? 'right' : 'left',
      nameTextStyle: { align: data.power_w ? 'right' : 'left' }, axisLine: { show: true } });
    if (data.cadence_rpm) yAxis.push({ key: 'cadence', type: 'value', name: '踏頻（rpm）', min: 0, position: 'right',
      offset: data.power_w ? 64 : 0, nameTextStyle: { align: 'left' }, axisLine: { show: true, lineStyle: { color: GREY } },
      splitLine: { show: false } });
    yAxis.forEach((axis, i) => { if (i) axis.splitLine = { show: false }; });
    series.forEach(item => { item.yAxisIndex = axisFor(item.yAxisIndex === 0 ? 'power' : item.yAxisIndex === 2 ? 'cadence' : 'emg'); });
    const instance = make(overlayHost, 480);
    instance.setOption({
      title: { text: '踏板＋肌電疊圖', subtext: '點圖例可加入或移除肌肉', left: 'center' },
      toolbox: toolbox(instance, '踏板＋肌電疊圖'),
      tooltip: { trigger: 'axis', axisPointer: { type: 'line' },
        valueFormatter: v => v == null ? '—' : Number(v).toFixed(2) },
      legend: { type: 'scroll', top: 50, left: 40, right: 40, selected },
      grid: { left: 64, right: data.power_w ? 120 : 60, top: 110, bottom: 60, containLabel: true },
      xAxis: { type: 'value', name: '時間（s）', nameLocation: 'middle', nameGap: 28, min: data.t[0], max: data.t.at(-1) },
      yAxis: yAxis.map(({ key, ...axis }) => axis),
      dataZoom: zoom, series,
    });
  }
})();
