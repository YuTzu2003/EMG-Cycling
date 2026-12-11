const readAnalysisData = (id) => {
  const element = document.getElementById(id);
  return element ? JSON.parse(element.textContent) : null;
};

document.addEventListener('DOMContentLoaded', () => {
  if (!window.EmgCharts) return;

  const session = readAnalysisData('session-chart-data');
  if (session) {
    const chartColor = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    window.EmgCharts.bars('emg-average-chart', session.emg_bars, '各肌肉 RMS 平均值', 'mean');
    window.EmgCharts.bars('emg-peak-chart', session.emg_bars, '各肌肉 RMS Peak 值', 'peak');
    window.EmgCharts.selectableEnvelope('emg-envelope-chart', 'envelope-muscle', session.emg_envelopes);
    window.EmgCharts.pedalSeries('pedal-power-chart', session.pedal_power_series, 'W', session.average_power_w, session.maximum_power_w, chartColor('--chart-power'));
    window.EmgCharts.pedalSeries('pedal-cadence-chart', session.pedal_cadence_series, 'rpm', session.average_cadence_rpm, session.maximum_cadence_rpm, chartColor('--chart-cadence'));
    window.EmgCharts.pedalSeries('pedal-balance-chart', session.pedal_balance_series, '%', null, null, chartColor('--chart-balance'), true);
  }

  const comparisonRows = readAnalysisData('comparison-chart-data');
  if (comparisonRows) window.EmgCharts.comparison('comparison-rms-chart', comparisonRows);
});
