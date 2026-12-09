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
                   labels: dict | None = None) -> Markup:
    """Full HTML block for the 「肌電特徵」 sub-tab: mains check, fatigue table, trend
    small-multiples (MDF then RMS) and a per-channel quality table.

    ``labels`` maps each channel (raw CSV column name) to the muscle it was
    recorded from, so the charts read "右股外側肌" rather than the column name."""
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
