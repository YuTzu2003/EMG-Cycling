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
        if mdf.get("p_value") is not None and mdf["p_value"] < 0.01:
            sig = ' <span class="sig">*</span>'
        rows.append(
            f'<tr><td>{escape(_label(row["channel"], labels))}</td>'
            f'<td>{_fmt(rms["start"], 3)} → {_fmt(rms["end"], 3)}</td>'
            f'<td>{_fmt(rms["percent"], 0, "%")}</td>'
            f'<td>{_fmt(mdf["start"], 1)} → {_fmt(mdf["end"], 1)}{sig}</td>'
            f'<td>{_fmt(mnf["start"], 1)} → {_fmt(mnf["end"], 1)}</td></tr>')
    parts.append(
        '<section class="feature-section feature-section--summary">'
        '<header class="feature-section-header"><div><h3>肌電特徵指標</h3></div>'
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
    profiles = pd.DataFrame(report.get("profiles") or [])
    sync = report.get("sync") or {}
    if cycles.empty:
        return Markup('<div class="surface empty">影片週期內沒有可分析的 EMG。</div>')
    # Every channel with cycles gets cards; the summary (which needs two cycles
    # in both the early and late thirds) only decides the order.
    ranked = [row["channel"] for row in report.get("summary") or []]
    order = [c for c in ranked if c in set(cycles.channel)] + [c for c in dict.fromkeys(cycles.channel) if c not in ranked]
    turns = cycles.drop_duplicates("cycle")
    cadence = 60 / (turns.end_s - turns.start_s)
    cov = float(cadence.std() / cadence.mean() * 100) if len(cadence) > 1 and cadence.mean() else None
    leg = "左" if sync.get("video_reference_side") == "L" else "右"
    parts = [
        '<div class="cycle-stat-row">'
        + _stat("有效踩踏圈", str(sync.get("valid_cycles", len(turns))))
        + _stat("中位踏頻", _fmt(float(cadence.median()), 1, " rpm"))
        + _stat("踏頻變異 CoV", _fmt(cov, 1, "%") if cov is not None else "--")
        + _stat("曲柄角度", "影片量測" if sync.get("angle_source") == "measured" else "依時間估計")
        + _stat("EMG 取樣率", _fmt(sync.get("fs_real_hz"), 0, " Hz"))
        + '</div>']
    first, last = int(cycles.cycle.min()), int(cycles.cycle.max())

    def name_of(channel: str) -> str:
        rows = cycles[cycles.channel == channel]
        return escape(str(rows.location_zh.iloc[0]) if len(rows) else channel)

    def channel_cards(metric: str, color: str) -> str:
        cards = []
        for channel in order:
            data = cycles[cycles.channel == channel].sort_values("cycle").dropna(subset=[metric])
            cards.append(f'<figure class="feature-card"><figcaption>{name_of(channel)}</figcaption>'
                         + _trend_svg(data.cycle.tolist(), data[metric].tolist(), float(last), color,
                                      start=float(first), labels=(f"原影片第 {first} 圈", f"第 {last} 圈")) + '</figure>')
        return '<div class="feature-grid">' + "".join(cards) + '</div>'

    parts.append('<h3 class="h6 mt-3">各肌肉 RMS 逐圈（振幅，mV）</h3>' + channel_cards("rms_mv", "#1479df"))
    parts.append('<h3 class="h6 mt-3">各肌肉 MDF 逐圈（中位頻率，Hz；下降代表疲勞）</h3>' + channel_cards("mdf_hz", "#c0392b"))
    shapes = []
    for channel in order:
        chan = profiles[profiles.channel == channel] if not profiles.empty else profiles
        start = chan[chan.phase == "start"].sort_values("angle_deg") if len(chan) else chan
        end = chan[chan.phase == "end"].sort_values("angle_deg") if len(chan) else chan
        centers = (start.angle_deg.tolist() or end.angle_deg.tolist()) if len(chan) else []
        shapes.append(f'<figure class="feature-card"><figcaption>{name_of(channel)}</figcaption>'
                      + _profile_svg(centers, start.mean_percent.tolist() if len(start) else [],
                                     end.mean_percent.tolist() if len(end) else [], span=360.0, labels=("0°", "360°"))
                      + '</figure>')
    parts.append(
        '<h3 class="h6 mt-3">曲柄角度活化波形（前段藍／後段紅）</h3>'
        f'<p class="text-secondary small mb-2">每一圈 = 影片中{leg}腳最低點到下一次最低點；橫軸為曲柄角度 0–360°'
        f'（0° = {leg}腳上死點，180° = {leg}腳下死點），縱軸為相對自身參考值 %。</p>'
        '<div class="feature-grid">' + "".join(shapes) + '</div>')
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


def _round_list(values, digits=3):
    import numpy as np
    return [None if v is None or not np.isfinite(v) else round(float(v), digits) for v in values]


def continuous_payload(result: dict, labels: dict | None = None) -> dict:
    """JSON for the interactive 踏板＋肌電 overlay and the DataLake cadence chart."""
    import numpy as np
    # A pedal field with no values at all (e.g. no power meter) is left out.
    pedal = {key: value for key, value in result["pedal"].items() if np.isfinite(value).any()}
    cadence = pedal.get("cadence_event_rpm")
    if cadence is None:
        cadence = pedal.get("cadence_rpm")
    channels = [{"channel": ch["channel"], "side": ch["side"], "label": _label(ch["channel"], labels),
                 "ref_mv": round(ch["ref_mv"], 4), "rms_mv": _round_list(result["rms_series"][ch["channel"]], 4)}
                for ch in result["channels"]]
    datalake = result.get("datalake") or {}
    return {"t": _round_list(result["grid_s"], 2),
            "power_w": _round_list(pedal["power_w"], 1) if pedal.get("power_w") is not None else None,
            "cadence_rpm": _round_list(cadence, 2) if cadence is not None else None,
            "left_balance_percent": _round_list(pedal["left_balance_percent"], 1)
            if pedal.get("left_balance_percent") is not None else None,
            "channels": channels, "curves": datalake.get("curves") or {},
            "shifts": {key: (datalake.get(key) or {}).get("shift_s")
                       for key in ("pedal_to_emg", "video_to_emg", "video_to_pedal")}}


def continuous_report(result: dict, labels: dict | None = None) -> Markup:
    """「連續踏板+EMG」 tab, after the teacher's DataLake method: the
    synchronisation check (cadence seen by each stream, EMG time base, shifts
    with r and runner-up r, closure) and every muscle's RMS on the same clock.
    Amplitude = activation, not force."""
    import numpy as np
    grid = result["grid_s"]
    pedal = result["pedal"]
    rms_series = result["rms_series"]
    datalake = result.get("datalake") or {}
    sync = result.get("sync") or {}
    means = datalake.get("mean_cadence") or {}
    timebase = datalake.get("timebase") or {}
    num = lambda value, digits=2, unit="": "—" if value is None or not np.isfinite(value) else f"{value:.{digits}f}{unit}"

    def offset_text(key):
        offset = datalake.get(key) or {}
        if offset.get("shift_s") is None:
            return "—"
        runner = offset.get("runner_up_r")
        return (f'{offset["shift_s"]:+.2f} s（r = {offset["r"]:.2f}'
                + (f'，次佳 {runner:.2f}' if runner is not None else '') + '）')

    stats = [(num(means.get("emg"), 1, " rpm"), "EMG 平均踏頻"), (num(means.get("pedal"), 1, " rpm"), "踏板平均踏頻")]
    if means.get("video") is not None:
        stats.append((num(means.get("video"), 1, " rpm"), "影片平均踏頻"))
    if timebase.get("ratio"):
        stats.append((f'{timebase["ratio"]:.4f}', "EMG 時基比例（1 = 正確）"))
        stats.append((f'{timebase["fs_implied"]:.0f} Hz', f'推算 EMG 取樣率（檔案 {timebase["fs_file"]:.1f} Hz）'))
    stats.append((escape(sync.get("state", "—")), "目前採用的對齊方式"))
    if sync.get("source") == "system_time":
        aligned = (f'踏板和 EMG 用兩台機器記錄的系統時間對齊後直接疊在一起'
                   f'（對齊殘差 {sync.get("residual_std_s", 0) * 1000:.0f} ms）。')
    else:
        aligned = f'這筆沒有可用的系統時間，改用「{sync.get("state", "—")}」對齊。'
    parts = ['<h3 class="h6">踏板＋肌電疊圖</h3>'
             f'<p class="text-secondary small mb-2">{escape(aligned)}踏頻、功率（有才畫）與所選肌肉的 RMS（200 ms 視窗、每 50 ms）'
             '共用同一條時間軸，可看每一圈踩下去時各肌肉爆發多大；下方拉桿可放大任一段。RMS ＝肌肉活化強度，非肌力。</p>'
             '<div class="continuous-charts" data-chart="overlay"></div>',
             '<h3 class="h6 mt-4">時間同步檢查（DataLake 方法）</h3>',
             '<div class="cycle-stat-grid">' + "".join(
                 f'<div class="cycle-stat"><span class="cycle-stat-value">{v}</span>'
                 f'<span class="cycle-stat-label">{escape(k)}</span></div>' for v, k in stats) + '</div>']
    rows = [("踏板 → EMG", offset_text("pedal_to_emg"))]
    if datalake.get("video_to_emg"):
        rows += [("影片 → EMG", offset_text("video_to_emg")), ("影片 → 踏板", offset_text("video_to_pedal"))]
        closure = (datalake.get("combined") or {}).get("closure_s")
        rows.append(("閉合誤差（三組位移不一致的程度）", num(closure, 2, " s")))
    verdict = []
    if timebase.get("ratio"):
        verdict.append("EMG 時基正確（三條踏頻平均差 < 1%）。" if timebase.get("ok") else
                       f'EMG 檔案時間軸被拉長約 {abs(timebase["ratio"] - 1) * 100:.1f}%（檔案取樣率與實際不符）；'
                       f'分析已用校正後的時間（時間比例 {sync.get("scale", 1):.4f}）。')
    verdict.append("踏板位移的最佳值明顯優於次佳值，可信。" if datalake.get("pedal_trusted") else
                   "踏板位移的最佳 r 與次佳 r 很接近，DataLake 判定不夠明確。")
    verdict.append("這裡只作檢查，疊圖的對齊用系統時間。" if sync.get("source") == "system_time" else "這裡只作檢查。")
    parts.append('<div class="table-responsive"><table class="table table-sm align-middle mb-2"><tbody>'
                 + "".join(f'<tr><th class="fw-normal text-secondary">{escape(k)}</th><td>{escape(v)}</td></tr>' for k, v in rows)
                 + '</tbody></table></div>'
                 f'<p class="text-secondary small mb-3">位移＝要加到後者時間上才能和前者對齊的秒數（已在共用時鐘上，接近 0 代表一致）。'
                 f'EMG 踏頻取自爆發最清楚的 4 條肌肉：{escape("、".join(_label(c, labels) for c in datalake.get("emg_cadence_channels") or []))}。'
                 + escape("".join(verdict)) + '</p>'
                 '<div class="continuous-charts" data-chart="cadence"></div>')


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
        '<h3 class="h6 mt-4">各肌肉 RMS 對時間（紅），背景灰線為踏頻</h3>'
        '<p class="text-secondary small mb-2">和 DataLake 一樣不做正規化：只能比同一條肌肉自己的變化，不要拿來比旁邊的肌肉。</p>'
        '<div class="feature-grid">' + "".join(cards) + '</div>')
    return Markup("".join(parts))
