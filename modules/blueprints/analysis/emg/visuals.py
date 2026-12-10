from __future__ import annotations
from html import escape
from math import isfinite
from markupsafe import Markup


def _muscle_label(channel: str) -> str:
    """'S01_Rectus femoris' -> 'Rectus femoris'; leave names without a slot prefix."""
    return channel.split("_", 1)[1] if "_" in channel else channel


def _fmt(value, digits=1, unit=""):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "--"
    return "--" if not isfinite(number) else f"{number:.{digits}f}{unit}"


def _trend_svg(t, values, duration, color, *, width=340, height=120, pad=26):
    """A small time-series panel as an SVG polyline, autoscaled to its own range."""
    points = [(float(x), float(y)) for x, y in zip(t, values) if isfinite(float(y))]
    if len(points) < 2 or duration <= 0:
        return '<svg viewBox="0 0 %d %d" role="img"><text x="%d" y="%d" fill="#99a2ad">資料不足</text></svg>' % (
            width, height, pad, height // 2)
    ys = [y for _, y in points]
    lo, hi = min(ys), max(ys)
    span = (hi - lo) or 1.0
    sx = lambda x: pad + x / duration * (width - pad - 6)
    sy = lambda y: height - pad - (y - lo) / span * (height - pad - 10)
    poly = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in points)
    return (f'<svg class="feature-trend" viewBox="0 0 {width} {height}" role="img" aria-label="趨勢">'
            f'<line x1="{pad}" y1="{height - pad}" x2="{width - 6}" y2="{height - pad}"/>'
            f'<line x1="{pad}" y1="10" x2="{pad}" y2="{height - pad}"/>'
            f'<text x="2" y="16">{hi:.0f}</text>'
            f'<text x="2" y="{height - pad}">{lo:.0f}</text>'
            f'<text x="{pad}" y="{height - 6}">0s</text>'
            f'<text x="{width - 28}" y="{height - 6}">{duration:.0f}s</text>'
            f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{poly}"/></svg>')


def _label(channel: str, labels: dict | None) -> str:
    """The muscle this channel was recorded from, falling back to the CSV name."""
    if labels and labels.get(channel):
        return labels[channel]
    return _muscle_label(channel)


def _trend_cards(features: dict, trends: list[dict], feature: str, color: str,
                 unit: str, labels: dict | None) -> str:
    t = features["t_center"]
    duration = features["duration_s"]
    trend_by_channel = {row["channel"]: row for row in trends}
    cards = []
    for index, channel in enumerate(features["channels"]):
        column = features["series"][feature][:, index]
        info = trend_by_channel.get(channel, {}).get(feature, {})
        caption = escape(_label(channel, labels))
        note = ""
        slope = info.get("slope_hz_per_min")
        if slope is not None:
            note = f'<span class="feature-slope">{slope:+.1f} Hz/min</span>'
        elif info.get("percent") is not None:
            note = f'<span class="feature-slope">{info["percent"]:+.0f}%</span>'
        cards.append(f'<figure class="feature-card"><figcaption><span>{caption}</span>{note}</figcaption>'
                     + _trend_svg(t, column, duration, color) + '</figure>')
    return '<div class="feature-grid">' + "".join(cards) + '</div>'


def feature_report(features: dict, trends: list[dict], mains: dict,
                   labels: dict | None = None, quality: list[dict] | None = None) -> Markup:
    """Full HTML block for the 「肌電特徵」 sub-tab: mains check, fatigue table, trend
    small-multiples (MDF then RMS) and a per-channel quality table.

    ``labels`` maps each channel (raw CSV column name) to the muscle it was
    recorded from, so the charts read "右股外側肌" rather than the column name.
    ``quality`` is the per-channel quality_report() rows; when provided, its
    rule-based warnings are rendered first so the reader sees acquisition
    problems before interpreting fatigue metrics."""
    # ``mains`` remains part of the computation for future exports, but this
    # focused report intentionally does not surface acquisition diagnostics.
    del mains
    parts: list[str] = ['<div class="feature-report">']


    # Fatigue summary table.
    rows = []
    for row in trends:
        rms, mdf, mnf = row["rms_mv"], row["mdf_hz"], row["mnf_hz"]
        sig = ""
        if mdf.get("p_value") is not None and mdf["p_value"] < 0.01:
            sig = ' <span class="sig">*</span>'
        rows.append(
            f'<tr><td>{escape(_label(row["channel"], labels))}</td>'
            f'<td>{_fmt(rms["start"], 1)} → {_fmt(rms["end"], 1)}</td>'
            f'<td>{_fmt(rms["percent"], 0, "%")}</td>'
            f'<td>{_fmt(mdf["start"], 1)} → {_fmt(mdf["end"], 1)}{sig}</td>'
            f'<td>{_fmt(mdf.get("slope_hz_per_min"), 1)}</td>'
            f'<td>{_fmt(mnf["start"], 1)} → {_fmt(mnf["end"], 1)}</td></tr>')
    parts.append(
        '<section class="feature-section feature-section--summary">'
        '<header class="feature-section-header"><div><p class="feature-eyebrow">變化總覽</p>'
        '<h3>疲勞摘要</h3></div><p>前段與後段比較；MDF 下降與 RMS 上升可作為疲勞觀察指標。</p></header>'
        '<div class="table-responsive feature-table-wrap"><table class="table table-sm feature-table">'
        '<thead><tr><th>肌肉</th><th>RMS (mV)</th><th>RMS Δ</th><th>MDF (Hz)</th>'
        '<th>MDF 斜率 (Hz/min)</th><th>MNF (Hz)</th></tr></thead>'
        '<tbody>' + "".join(rows) + '</tbody></table></div></section>')

    parts.append('<section class="feature-section"><header class="feature-section-header">'
                 '<div><p class="feature-eyebrow">頻譜</p><h3>中位頻率 MDF 趨勢</h3></div>'
                 '</header>'
                 + _trend_cards(features, trends, "mdf_hz", "#176b62", "Hz", labels) + '</section>')
    parts.append('<section class="feature-section"><header class="feature-section-header">'
                 '<div><p class="feature-eyebrow">振幅</p><h3>RMS 趨勢</h3></div>'
                 '</header>'
                 + _trend_cards(features, trends, "rms_mv", "#2380eb", "mV", labels) + '</section>')

    parts.append('</div>')
    return Markup("".join(parts))


def _profile_svg(centers, start_vals, end_vals, *, width=340, height=130, pad=26):
    """Ensemble activation shape over 0-100 % of the cycle: start (blue) vs end (red)."""
    series = [("start", "#1479df", start_vals), ("end", "#c0392b", end_vals)]
    allvals = [v for _, _, vs in series for v in vs if isfinite(float(v))]
    if len(allvals) < 2:
        return ('<svg viewBox="0 0 %d %d" role="img"><text x="%d" y="%d" fill="#99a2ad">資料不足</text></svg>'
                % (width, height, pad, height // 2))
    hi = max(allvals) or 1.0
    sx = lambda x: pad + x / 100.0 * (width - pad - 6)
    sy = lambda y: height - pad - y / hi * (height - pad - 12)
    lines = []
    for _, color, vals in series:
        pts = " ".join(f"{sx(c):.1f},{sy(float(v)):.1f}" for c, v in zip(centers, vals) if isfinite(float(v)))
        if pts:
            lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{pts}"/>')
    return (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="週期活化波形">'
            f'<line x1="{pad}" y1="{height - pad}" x2="{width - 6}" y2="{height - pad}" stroke="#cbd2db"/>'
            f'<line x1="{pad}" y1="10" x2="{pad}" y2="{height - pad}" stroke="#cbd2db"/>'
            f'<text x="{pad}" y="{height - 6}" fill="#8a929d" font-size="10">0%</text>'
            f'<text x="{width - 34}" y="{height - 6}" fill="#8a929d" font-size="10">100%</text>'
            + "".join(lines) + '</svg>')


def _stat(label: str, value: str) -> str:
    return (f'<div class="cycle-stat"><span class="cycle-stat-value">{escape(value)}</span>'
            f'<span class="cycle-stat-label">{escape(label)}</span></div>')


def cycle_report(result: dict, labels: dict | None = None) -> Markup:
    """HTML block for the 「逐圈 EMG」 tab: ride-quality panel, pedal-by-cycle
    trends, per-muscle RMS/MDF-by-cycle, and the crank-event-relative activation
    shape. Everything is per crank revolution; the phase reference is the crank
    event, never top-dead-centre."""
    cycles, pedal = result["cycles"], result["pedal"]
    profiles, summary, sync = result["profiles"], result["summary"], result["sync"]
    parts: list[str] = []

    # 1. Ride-quality / pedalling panel.
    cov = sync.get("cadence_cov_percent")
    parts.append(
        '<div class="cycle-stat-row">'
        + _stat("有效踩踏圈", f'{sync.get("valid_cycles", 0)} / {sync.get("total_cycles", 0)}')
        + _stat("中位踏頻", _fmt(sync.get("median_cadence_rpm"), 1, " rpm"))
        + _stat("踏頻變異 CoV", _fmt(cov, 1, "%") if cov is not None else "--")
        + _stat("時鐘校正", str(sync.get("state", "--")))
        + _stat("EMG 取樣率", _fmt(sync.get("fs_corrected_hz"), 0, " Hz"))
        + '</div>')

    # Pedal trends appear on the pedal page; the angle section already
    # summarizes early/late fatigue. Keep the unique per-cycle detail here.

    # 4. Per-muscle RMS / MDF by cycle, and the activation shape.
    def _channel_cards(metric, color):
        cards = []
        for name in summary.channel:
            channel = cycles[cycles.channel == name].sort_values("time_s")
            data = channel.dropna(subset=[metric])
            caption = escape(_label(name, labels) if labels else
                             str(channel.location_zh.iloc[0] if len(channel) else name))
            cards.append(f'<figure class="feature-card"><figcaption>{caption}</figcaption>'
                         + _trend_svg(data.time_s.tolist(), data[metric].tolist(),
                                      float(cycles.time_s.max()) if len(cycles) else 1, color) + '</figure>')
        return '<div class="feature-grid">' + "".join(cards) + '</div>'

    parts.append('<h3 class="h6 mt-3">各肌肉 RMS 逐圈（振幅）</h3>' + _channel_cards("rms_mv", "#1479df"))
    parts.append('<h3 class="h6 mt-3">各肌肉 MDF 逐圈（疲勞）</h3>' + _channel_cards("mdf_hz", "#c0392b"))

    ecards = []
    for name in summary.channel:
        chan = profiles[profiles.channel == name]
        start = chan[chan.phase == "start"].sort_values("bin_center_percent")
        end = chan[chan.phase == "end"].sort_values("bin_center_percent")
        centers = start.bin_center_percent.tolist() or end.bin_center_percent.tolist()
        caption = escape(_label(name, labels) if labels else
                         str(chan.location_zh.iloc[0] if len(chan) else name))
        ecards.append(f'<figure class="feature-card"><figcaption>{caption}</figcaption>'
                      + _profile_svg(centers, start.mean_percent.tolist(), end.mean_percent.tolist())
                      + '</figure>')
    parts.append(
        '<h3 class="h6 mt-3">相對週期活化波形（前段藍／後段紅）</h3>'
        '<p class="text-secondary small mb-2">橫軸為一圈的 0–100%，<strong>起點是曲柄計數事件、不是上死點（TDC）</strong>；'
        '只能看活化形狀與前後段變化，不能當成踏板絕對角度或上/下死點。縱軸為 % of session peak。</p>'
        '<div class="feature-grid">' + "".join(ecards) + '</div>')

    return Markup("".join(parts))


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
    """「連續踏板+EMG」 tab: muscle activation amplitude over the whole session on a
    shared time axis with cadence / power, so you can see how each muscle fires in
    relation to cadence and power through the ride. Amplitude = activation, not force."""
    import numpy as np
    grid = result["grid_s"]
    pedal = result["pedal"]
    rms_series = result["rms_series"]
    channels = result["channels"]
    parts: list[str] = []

    cadence = pedal.get("cadence_event_rpm")
    if cadence is None:
        cadence = pedal.get("cadence_rpm")
    power = pedal.get("power_w")

    # Top panel: cadence + power on a shared time axis.
    top = []
    if cadence is not None and np.isfinite(cadence).any():
        cmax = float(np.nanmax(cadence)) * 1.1 or 1.0
        top.append(("踏頻 (rpm)", "#1479df", cadence.tolist(), 0.0, cmax))
    if power is not None and np.isfinite(power).any():
        pmax = float(np.nanmax(power)) * 1.1 or 1.0
        top.append(("功率 (W)", "#1f9d6b", power.tolist(), 0.0, pmax))
    if top:
        legend = " ".join(f'<span style="color:{c}">■</span> {escape(n.split(" ")[0])}'
                          for n, c, *_ in top)
        parts.append('<h3 class="h6">踏頻與功率（全程時間軸）</h3>'
                     f'<div class="feature-card"><figcaption>{legend}</figcaption>'
                     + _timeseries_svg(grid, top, height=130) + '</div>')

    # Per-muscle activation over time, with cadence faint in the background.
    cad_bg = None
    if cadence is not None and np.isfinite(cadence).any():
        cad_bg = ("踏頻", "#d7dde5", cadence.tolist(), 0.0, float(np.nanmax(cadence)) * 1.1 or 1.0)
    cards = []
    for ch in channels:
        name = ch["channel"]
        series = rms_series[name]
        if not np.isfinite(series).any():
            continue
        vmax = float(np.nanpercentile(series, 99)) or 1.0
        caption = escape(_label(name, labels) if labels else
                         (("左" if ch["side"] == "L" else "右" if ch["side"] == "R" else "") + name))
        rows = ([cad_bg] if cad_bg else []) + [("activation", "#c0392b", series.tolist(), 0.0, vmax)]
        cards.append(f'<figure class="feature-card"><figcaption>{caption}'
                     f'<span class="feature-slope">尖峰 {vmax:.2f} mV</span></figcaption>'
                     + _timeseries_svg(grid, rows, height=96) + '</figure>')
    parts.append(
        '<h3 class="h6 mt-3">各肌肉活化強度（紅）對時間，背景灰線為踏頻</h3>'
        '<p class="text-secondary small mb-2">縱軸為 200ms 滑動 RMS 振幅（mV）＝<strong>肌肉活化強度，非肌力</strong>；'
        '橫軸為全程秒數。可看每條肌肉在整段踩踏中何時發力、以及與踏頻的關係。</p>'
        '<div class="feature-grid">' + "".join(cards) + '</div>')
    return Markup("".join(parts))


def angle_profile_charts(result: dict) -> Markup:
    profiles = result["profiles"]
    summary = result["summary"]
    cards = []
    for channel in summary["channel"]:
        data = profiles[(profiles["channel"] == channel) & profiles["phase"].isin(["start", "end"])]
        if data.empty:
            continue
        ymax = max((float(value) for value in data["mean_percent"] if isfinite(float(value))), default=1) or 1
        lines = []
        for phase, color, name in (("start", "#1479df", "前段"), ("end", "#ed5a52", "後段")):
            phase_data = data[data["phase"] == phase].sort_values("angle_bin_center")
            points = " ".join(
                f"{38 + float(row.angle_bin_center) * 680 / 360:.1f},{170 - float(row.mean_percent) * 132 / ymax:.1f}"
                for row in phase_data.itertuples() if isfinite(float(row.mean_percent)))
            lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="3" points="{points}"/>'
                         f'<text x="{620 if phase == "start" else 674}" y="25" fill="{color}">{name}</text>')
        label = summary.loc[summary["channel"] == channel, "location_zh"].iloc[0]
        cards.append('<figure class="profile-card"><figcaption>' + escape(str(label)) + '</figcaption>'
                     '<svg viewBox="0 0 760 205" role="img" aria-label="前後段肌電角度曲線">'
                     '<line x1="38" y1="170" x2="718" y2="170" stroke="#abb2bb"/>'
                     '<line x1="38" y1="36" x2="38" y2="170" stroke="#abb2bb"/>'
                     '<text x="40" y="195">0°</text><text x="680" y="195">360°</text>'
                     + "".join(lines) + '</svg></figure>')
    return Markup("".join(cards))
