from __future__ import annotations
from html import escape
from math import isfinite
from markupsafe import Markup
from modules.blueprints.analysis.emg.sensor_mapping import chineseChannelName, defaultMappings


def _fmt(value, digits=1, unit=""):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "--"
    return "--" if not isfinite(number) else f"{number:.{digits}f}{unit}"


def _trend_svg(t, values, duration, color, *, width=340, height=120, pad=26, start=0.0, labels=None):
    """A small trend panel as an SVG polyline over x in [start, duration], autoscaled in y.

    ``labels`` = (left, right) axis text; seconds by default.
    """
    points = [(float(x), float(y)) for x, y in zip(t, values) if isfinite(float(y))]
    if len(points) < 2 or duration <= start:
        return '<svg viewBox="0 0 %d %d" role="img"><text x="%d" y="%d" fill="#99a2ad">資料不足</text></svg>' % (
            width, height, pad, height // 2)
    left, right = labels or (f"{start:.0f}s", f"{duration:.0f}s")
    ys = [y for _, y in points]
    lo, hi = min(ys), max(ys)
    span = (hi - lo) or 1.0
    sx = lambda x: pad + (x - start) / (duration - start) * (width - pad - 6)
    sy = lambda y: height - pad - (y - lo) / span * (height - pad - 10)
    poly = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in points)
    return (f'<svg class="feature-trend" viewBox="0 0 {width} {height}" role="img" aria-label="趨勢">'
            f'<line x1="{pad}" y1="{height - pad}" x2="{width - 6}" y2="{height - pad}"/>'
            f'<line x1="{pad}" y1="10" x2="{pad}" y2="{height - pad}"/>'
            f'<text x="2" y="16">{hi:.3g}</text>'
            f'<text x="2" y="{height - pad}">{lo:.3g}</text>'
            f'<text x="{pad}" y="{height - 6}">{left}</text>'
            f'<text x="{width - 6}" y="{height - 6}" text-anchor="end">{right}</text>'
            f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{poly}"/></svg>')


def _label(channel: str, labels: dict | None) -> str:
    """Display a Chinese muscle name even when no session labels were supplied."""
    if labels and labels.get(channel):
        return labels[channel]
    return chineseChannelName(channel, defaultMappings())


def feature_report(trends: list[dict], labels: dict | None = None) -> Markup:
    """Numerical EMG feature summary paired with the interactive fatigue curves.

    ``labels`` maps raw CSV columns to their recorded Chinese muscle names.
    """
    parts: list[str] = ['<div class="feature-report">']


    # Fatigue summary table.
    rows = []
    for row in trends:
        rms, mdf, mnf = row["rms_mv"], row["mdf_hz"], row["mnf_hz"]
        sig = ""
        mdf_value = _fmt(mdf["start"], 1) + " → " + _fmt(mdf["end"], 1)
        if mdf.get("p_value") is not None and mdf["p_value"] < 0.01:
            sig = ' <span class="sig">*</span>'
            mdf_value = f'<strong>{mdf_value}</strong>'
        rows.append(
            f'<tr><td>{escape(_label(row["channel"], labels))}</td>'
            f'<td>{_fmt(rms["start"], 3)} → {_fmt(rms["end"], 3)}</td>'
            f'<td>{_fmt(rms["percent"], 0, "%")}</td>'
            f'<td>{mdf_value}{sig}</td>'
            f'<td>{_fmt(mnf["start"], 1)} → {_fmt(mnf["end"], 1)}</td></tr>')
    parts.append(
        '<section class="feature-section feature-section--summary">'
        '<header class="feature-section-header"><div><h3>肌肉訊號前後段比較</h3></div>'
        '<p>前後段 RMS、MDF、MNF；趨勢見下方曲線。<span class="sig">*</span> 表示 MDF 前後比較 p &lt; 0.01。</p></header>'
        '<div class="table-responsive feature-table-wrap"><table class="table table-sm feature-table">'
        '<thead><tr><th>肌肉</th><th>RMS (mV)</th><th>RMS Δ</th><th>MDF (Hz)</th>'
        '<th>MNF (Hz)</th></tr></thead>'
        '<tbody>' + "".join(rows) + '</tbody></table></div></section>')

    parts.append('</div>')
    return Markup("".join(parts))


def _profile_svg(centers, start_vals, end_vals, *, width=340, height=130, pad=26,
                 span=100.0, labels=("0%", "100%")):
    """Ensemble activation shape over one cycle (0..span on x): start (blue) vs end (red)."""
    series = [("start", "#1479df", start_vals), ("end", "#c0392b", end_vals)]
    allvals = [v for _, _, vs in series for v in vs if isfinite(float(v))]
    if len(allvals) < 2:
        return ('<svg viewBox="0 0 %d %d" role="img"><text x="%d" y="%d" fill="#99a2ad">資料不足</text></svg>'
                % (width, height, pad, height // 2))
    hi = max(allvals) or 1.0
    sx = lambda x: pad + x / span * (width - pad - 6)
    sy = lambda y: height - pad - y / hi * (height - pad - 12)
    lines = []
    for _, color, vals in series:
        pts = " ".join(f"{sx(c):.1f},{sy(float(v)):.1f}" for c, v in zip(centers, vals) if isfinite(float(v)))
        if pts:
            lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{pts}"/>')
    return (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="週期活化波形">'
            f'<line x1="{pad}" y1="{height - pad}" x2="{width - 6}" y2="{height - pad}" stroke="#cbd2db"/>'
            f'<line x1="{pad}" y1="10" x2="{pad}" y2="{height - pad}" stroke="#cbd2db"/>'
            f'<text x="{pad}" y="{height - 6}" fill="#8a929d" font-size="10">{labels[0]}</text>'
            f'<text x="{width - 34}" y="{height - 6}" fill="#8a929d" font-size="10">{labels[1]}</text>'
            + "".join(lines) + '</svg>')


def _stat(label: str, value: str) -> str:
    return (f'<div class="cycle-stat"><span class="cycle-stat-value">{escape(value)}</span>'
            f'<span class="cycle-stat-label">{escape(label)}</span></div>')


def cycle_report(report: dict) -> Markup:
    """HTML block for the 「逐圈 EMG」 tab, built on the video cycles.

    One cycle = one revolution from the tracked ankle's lowest point to the
    next (the same cycles as every other combined-analysis tab): pedalling
    panel, per-muscle RMS / MDF by cycle, and the start/end activation shape
    over the measured crank angle (0 deg = top dead centre).
    """
    import pandas as pd

    cycles = pd.DataFrame(report.get("cycles") or [])
    if cycles.empty:
        return Markup('<div class="surface empty">影片週期內沒有可分析的 EMG。</div>')
    return Markup(
        '<section class="surface form-panel cycle-trend-section" aria-label="RMS 逐圈變化">'
        '<div id="cycle-rms-trend" class="qt-chart cycle-trend-chart"></div></section>'
        '<section class="surface form-panel cycle-trend-section" aria-label="MDF 逐圈變化">'
        '<div id="cycle-mdf-trend" class="qt-chart cycle-trend-chart"></div></section>'
    )


def _line_points(t, values, x0, x1, y0, y1, tmin, tmax, vmin, vmax):
    """Build one or more SVG polyline point-strings, split at NaN gaps."""
    span = (vmax - vmin) or 1.0
    tspan = (tmax - tmin) or 1.0
    sx = lambda tv: x0 + (tv - tmin) / tspan * (x1 - x0)
    sy = lambda v: y1 - (v - vmin) / span * (y1 - y0)
    runs, cur = [], []
    for tv, v in zip(t, values):
        if v is None or not isfinite(float(v)):
            if cur:
                runs.append(cur); cur = []
            continue
        cur.append(f"{sx(float(tv)):.1f},{sy(float(v)):.1f}")
    if cur:
        runs.append(cur)
    return runs


def _timeseries_svg(t, series, *, width=640, height=120, pad_l=38, pad_b=16, pad_t=6):
    """series: list of (label, color, values, vmin, vmax). Shared time x-axis."""
    tmin, tmax = float(min(t)), float(max(t))
    x0, x1, y0, y1 = pad_l, width - 6, pad_t, height - pad_b
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" preserveAspectRatio="none">']
    parts.append(f'<line x1="{x0}" y1="{y1}" x2="{x1}" y2="{y1}" stroke="#cbd2db"/>')
    parts.append(f'<line x1="{x0}" y1="{y0}" x2="{x0}" y2="{y1}" stroke="#cbd2db"/>')
    for label, color, values, vmin, vmax in series:
        for run in _line_points(t, values, x0, x1, y0, y1, tmin, tmax, vmin, vmax):
            if len(run) > 1:
                parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.5" '
                             f'points="{" ".join(run)}"/>')
    parts.append(f'<text x="{x0}" y="{height-4}" fill="#8a929d" font-size="9">{tmin:.0f}s</text>')
    parts.append(f'<text x="{x1-20}" y="{height-4}" fill="#8a929d" font-size="9">{tmax:.0f}s</text>')
    parts.append('</svg>')
    return "".join(parts)


def continuous_report(result: dict, labels: dict | None = None) -> Markup:
    """Render each muscle's signal with cadence on the aligned time axis."""
    import numpy as np
    grid = result["grid_s"]
    pedal = result["pedal"]
    rms_series = result["rms_series"]
    parts = []

    cadence = pedal.get("cadence_event_rpm")
    if cadence is None:
        cadence = pedal.get("cadence_rpm")
    cad_bg = None
    if cadence is not None and np.isfinite(cadence).any():
        cad_bg = ("踏頻", "#d7dde5", cadence.tolist(), 0.0, float(np.nanmax(cadence)) * 1.1 or 1.0)
    cards = []
    for ch in result["channels"]:
        name = ch["channel"]
        series = rms_series[name]
        if not np.isfinite(series).any():
            continue
        vmax = float(np.nanpercentile(series, 99)) or 1.0
        caption = escape(_label(name, labels))
        rows = ([cad_bg] if cad_bg else []) + [("activation", "#c0392b", series.tolist(), 0.0, vmax)]
        cards.append(f'<figure class="feature-card"><figcaption>{caption}'
                     f'<span class="feature-slope">平均 {ch.get("mean_mv", 0):.2f}・尖峰 {vmax:.2f} mV</span></figcaption>'
                     + _timeseries_svg(grid, rows, height=96) + '</figure>')
    parts.append(
        '<h3 class="h6 mt-4">肌肉訊號與踏頻隨時間變化</h3>'
        '<p class="text-secondary small mb-2">和 DataLake 一樣不做正規化：只能比同一條肌肉自己的變化，不要拿來比旁邊的肌肉。</p>'
        '<div class="feature-grid">' + "".join(cards) + '</div>')
    return Markup("".join(parts))
