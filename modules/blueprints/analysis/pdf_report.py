from __future__ import annotations
import io
import math
import textwrap
from collections import defaultdict
from pathlib import Path
import numpy as np
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.lines import Line2D

def _font() -> FontProperties:
    candidates = (
        Path('C:/Windows/Fonts/NotoSansTC-VF.ttf'),
        Path('C:/Windows/Fonts/msjh.ttc'),
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
        Path('/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc'),
    )
    path = next((item for item in candidates if item.is_file()), None)
    if path is None:
        raise RuntimeError('找不到可用的中文字型，無法建立 PDF。')
    return FontProperties(fname=str(path))


def _number(value, unit='', digits=1) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return '—'
    return f'{number:.{digits}f}{unit}' if math.isfinite(number) else '—'


def _text(value) -> str:
    return str(value if value is not None else '—')


def _page(title: str, font: FontProperties, *, landscape: bool = True) -> Figure:
    figure = Figure(figsize=(11.69, 8.27) if landscape else (8.27, 11.69), facecolor='white')
    figure.text(.055, .945, '復健騎乘分析', fontproperties=font, fontsize=9, color='#626268')
    figure.text(.055, .902, title, fontproperties=font, fontsize=17, color='#1d1d1f')
    figure.add_artist(Line2D([.055, .945], [.882, .882], transform=figure.transFigure, color='#d4d4d8', linewidth=1))
    figure.text(.945, .035, '復健騎乘分析 · 測試資料報告', ha='right', fontproperties=font, fontsize=8, color='#626268')
    return figure


def _lines(pdf: PdfPages, title: str, lines: list[str], font: FontProperties) -> None:
    wrapped = []
    for line in lines:
        wrapped.extend(textwrap.wrap(_text(line), width=55, break_long_words=True) or [''])
    for start in range(0, max(len(wrapped), 1), 31):
        figure = _page(title if start == 0 else f'{title}（續）', font)
        y = .845
        for line in wrapped[start:start + 31]:
            figure.text(.065, y, line, fontproperties=font, fontsize=10, color='#34343a')
            y -= .025
        pdf.savefig(figure)


def _table(pdf: PdfPages, title: str, headers: list[str], rows: list[tuple], font: FontProperties,
           *, widths: list[float] | None = None, per_page: int = 17) -> None:
    if not rows:
        _lines(pdf, title, ['沒有可列出的資料。'], font)
        return
    for start in range(0, len(rows), per_page):
        figure = _page(title if start == 0 else f'{title}（續）', font, landscape=True)
        axis = figure.add_axes([.045, .11, .91, .72])
        axis.axis('off')
        segment = rows[start:start + per_page]
        cells = [[_text(value)[:45] for value in row] for row in segment]
        table = axis.table(cellText=cells, colLabels=headers, colWidths=widths,
                           cellLoc='left', colLoc='left', bbox=[0, 0, 1, 1])
        table.auto_set_font_size(False)
        table.set_fontsize(8)
        for (row_index, _), cell in table.get_celld().items():
            cell.set_edgecolor('#e6e6e9')
            cell.set_linewidth(.5)
            cell.set_facecolor('#f7f7f8' if row_index == 0 else 'white')
            cell.get_text().set_fontproperties(font)
            cell.get_text().set_fontsize(8)
        pdf.savefig(figure)


def _plot_pages(pdf: PdfPages, title: str, series: list[tuple[str, list[tuple[float, float]], str]],
                font: FontProperties, *, unit: str = '') -> None:
    if not series:
        return
    for start in range(0, len(series), 4):
        figure = _page(title if start == 0 else f'{title}（續）', font, landscape=True)
        for index, (label, points, color) in enumerate(series[start:start + 4], 1):
            axis = figure.add_subplot(2, 2, index)
            stride = max(1, len(points) // 1000)
            sampled = points[::stride]
            if sampled:
                axis.plot([x for x, _ in sampled], [y for _, y in sampled], color=color, linewidth=1.5)
            axis.set_title(label, fontproperties=font, fontsize=10, loc='left')
            axis.set_xlabel('秒' if unit != '%' else '角度', fontproperties=font, fontsize=8)
            axis.set_ylabel(unit, fontproperties=font, fontsize=8)
            axis.tick_params(labelsize=7)
            axis.grid(color='#e6e6e9', linewidth=.6)
        figure.subplots_adjust(left=.08, right=.95, bottom=.09, top=.82, hspace=.47, wspace=.23)
        pdf.savefig(figure)


def _points(rows: list[dict], key: str) -> list[tuple[float, float]]:
    points = []
    for row in rows:
        try:
            x, y = float(row.get('time_s')), float(row.get(key))
        except (TypeError, ValueError):
            continue
        if math.isfinite(x) and math.isfinite(y):
            points.append((x, y))
    return points


def _video_phase_figures(pdf: PdfPages, profiles: list[dict], font: FontProperties) -> None:
    """Heatmap and polar figures use the pedal angle on each muscle's side."""
    all_rows = [row for row in profiles if row.get('phase') == 'all']
    channels = sorted({row.get('channel') for row in all_rows if row.get('channel')})
    if not channels:
        return
    bins = sorted({float(row['angle_deg']) for row in all_rows})
    matrix = np.full((len(channels), len(bins)), np.nan)
    for row in all_rows:
        if row.get('mean_percent') is not None:
            matrix[channels.index(row['channel']), bins.index(float(row['angle_deg']))] = float(row['mean_percent'])
    figure = _page('肌群踩踏角度熱圖', font)
    axis = figure.add_subplot(111)
    image = axis.imshow(matrix, aspect='auto', vmin=0, vmax=100, cmap='magma',
                        extent=(0, 360, len(channels) - .5, -.5))
    axis.set_yticks(range(len(channels)), channels, fontproperties=font)
    axis.set_xlabel('各肌肉同側腳的踩踏角度（0° 為最高點，180° 為最低點）', fontproperties=font)
    axis.set_xticks(range(0, 361, 45))
    colorbar = figure.colorbar(image, ax=axis)
    colorbar.set_label('肌肉活化程度 %', fontproperties=font)
    figure.subplots_adjust(left=.17, right=.9, bottom=.12, top=.83)
    pdf.savefig(figure)
    for offset in range(0, len(channels), 4):
        figure = _page('肌肉踩踏角度圓形圖', font)
        for index, channel in enumerate(channels[offset:offset + 4], 1):
            axis = figure.add_subplot(2, 2, index, projection='polar')
            for phase, label, color in (('start', '前段', '#34343a'), ('end', '後段', '#176b62')):
                curve = sorted((row for row in profiles if row.get('channel') == channel and row.get('phase') == phase
                                and row.get('mean_percent') is not None), key=lambda row: row['angle_deg'])
                if curve:
                    theta = np.radians([float(row['angle_deg']) for row in curve])
                    value = np.array([float(row['mean_percent']) for row in curve])
                    axis.plot(np.r_[theta, theta[0]], np.r_[value, value[0]], color=color, label=label)
            axis.set_title(channel, fontproperties=font, fontsize=9)
            axis.set_theta_zero_location('N')
            axis.set_theta_direction(-1)
            axis.set_xticks(np.linspace(0, 2 * np.pi, 8, endpoint=False),
                            [f'{value}°' for value in range(0, 360, 45)])
            if axis.lines:
                axis.legend(prop=font, fontsize=6)
        figure.subplots_adjust(left=.08, right=.95, bottom=.08, top=.82, hspace=.45, wspace=.3)
        pdf.savefig(figure)


def build_session_pdf(record: dict, document: dict, analysis: dict, *, pedal_summary=None,
                      pedal_performance=None, files: list[dict] | None = None,
                      angle_error: str | None = None,
                      video_cycle_report: dict | None = None) -> bytes:
    """Create one PDF containing the available EMG, pedal, trainer and angle results."""
    font = _font()
    output = io.BytesIO()
    channels = document.get('channels') or {}
    emg = document.get('emg') or []
    pedal = document.get('pedal') or []
    trainer = document.get('trainer') or []
    with PdfPages(output, metadata={'Title': '復健騎乘分析測試報告', 'Author': '復健騎乘分析'}) as pdf:
        _lines(pdf, '測試概況', [
            f"受測者：{record.get('patient_name') or record.get('name') or record.get('patient_id')}",
            f"病歷編號：{record.get('patient_id')}",
            f"測試開始：{_text(record.get('started_at'))[:19].replace('T', ' ')}",
            f"測試狀態：{_text(record.get('status'))}",
            f"資料來源：{'Qt 直接收集' if record.get('source') == 'qt' else '測試上傳'}",
            f"騎乘時間：{_number(analysis.get('duration_s'), ' 秒', 0)}",
            f"肌電資料：{len(emg)} 筆；踏板資料：{len(pedal)} 筆；訓練器資料：{len(trainer)} 筆",
            '',
            '本報告以資料庫中的同次測試產生。沒有保存原始訊號或曲柄事件時，無法重建完整的踩踏角度分析。',
        ], font)

        emg_rows = []
        by_slot = defaultdict(list)
        for point in emg:
            by_slot[str(point.get('slot'))].append(point)
        for slot, item in sorted((analysis.get('emg') or {}).items(), key=lambda pair: str(pair[0])):
            key = str(slot)
            metadata = channels.get(key) or {}
            peak = max((float(point['rms_peak_mv']) for point in by_slot[key]
                        if point.get('rms_peak_mv') is not None), default=None)
            emg_rows.append((f'S{int(slot):02d}' if key.isdigit() else f'S{key}',
                             metadata.get('label') or metadata.get('mapping_name') or '未設定',
                             _number((item.get('rms_mv') or {}).get('mean'), digits=3),
                             _number(peak, digits=3),
                             _number(item.get('early_rms_mv'), digits=3),
                             _number(item.get('late_rms_mv'), digits=3),
                             '、'.join(item.get('quality') or []) or '良好'))
        _table(pdf, '肌電分析', ['通道', '肌肉', '平均 RMS', '峰值 RMS', '前段 RMS', '後段 RMS', '品質'],
               emg_rows, font, widths=[.08, .26, .12, .12, .12, .12, .18])
        emg_series = [(f"S{slot} {(_text((channels.get(slot) or {}).get('label') or '肌肉'))}",
                       _points(points, 'rms_peak_mv') or _points(points, 'rms_mv'), '#176b62')
                      for slot, points in sorted(by_slot.items())]
        _plot_pages(pdf, '肌電 RMS 包絡線', emg_series, font, unit='mV')

        if pedal:
            details = []
            if pedal_summary:
                details.extend([
                    ('測試時間', _number(pedal_summary.get('duration_seconds'), ' 秒', 0)),
                    ('平均 / 最大功率', f"{_number(pedal_summary.get('average_power_w'), ' W')} / {_number(pedal_summary.get('maximum_power_w'), ' W')}"),
                    ('平均 / 最大踏頻', f"{_number(pedal_summary.get('average_cadence_rpm'), ' rpm')} / {_number(pedal_summary.get('maximum_cadence_rpm'), ' rpm')}"),
                    ('左 / 右平衡', f"{_number(pedal_summary.get('average_left_balance_percent'), ' %')} / {_number(pedal_summary.get('average_right_balance_percent'), ' %')}"),
                    ('左 / 右估計功率', f"{_number(pedal_summary.get('average_left_power_w'), ' W')} / {_number(pedal_summary.get('average_right_power_w'), ' W')}"),
                ])
            if pedal_performance:
                for label, key, unit in [('正規化功率', 'normalized_power_w', ' W'), ('強度係數', 'intensity_factor', ''),
                                         ('訓練負荷 TSS', 'tss', ''), ('累積輸出', 'energy_kj', ' kJ'),
                                         ('5 秒峰值', 'peak_5s_w', ' W'), ('60 秒峰值', 'peak_60s_w', ' W')]:
                    details.append((label, _number(pedal_performance.get(key), unit)))
            _table(pdf, '踏板摘要與訓練效能', ['指標', '數值'], details, font, widths=[.36, .64])
            pedal_series = [(title, _points(pedal, key), color) for title, key, color in
                            [('功率', 'power_w', '#8a551e'), ('踏頻', 'cadence_rpm', '#176b62'),
                             ('左腳平衡', 'left_balance_percent', '#34343a')]]
            _plot_pages(pdf, '踏板時間序列', pedal_series, font)
            zones = (pedal_performance or {}).get('zones') or []
            if zones:
                _table(pdf, '踏板訓練區間', ['區間', '功率範圍', '時間', '比例'],
                       [(zone.get('name'), zone.get('bounds'), f"{zone.get('seconds')} 秒",
                         _number(zone.get('percent'), ' %')) for zone in zones], font)
        else:
            _lines(pdf, '踏板分析', ['此測試沒有踏板時間序列資料。'], font)

        if trainer:
            trainer_rows = []
            for label, key, unit in [('平均速度', 'speed_kph', ' km/h'), ('平均功率', 'power_watts', ' W'),
                                     ('平均踏頻', 'cadence_rpm', ' rpm'), ('最高累積距離', 'session_distance_meters', ' m'),
                                     ('平均阻力等級', 'resistance_level', '')]:
                stats = (analysis.get('trainer') or {}).get(key) or {}
                trainer_rows.append((label, _number(stats.get('max') if key == 'session_distance_meters' else stats.get('mean'), unit)))
            _table(pdf, '訓練器摘要', ['指標', '數值'], trainer_rows, font, widths=[.36, .64])
            _plot_pages(pdf, '訓練器功率', [('功率', _points(trainer, 'power_watts'), '#34343a')], font, unit='W')

        segments = analysis.get('resistance_segments') or []
        if segments:
            _table(pdf, '阻力區段', ['阻力', '時間', '平均功率', '平均踏頻'],
                   [(_number(row.get('resistance')), _number(row.get('seconds'), ' 秒', 0),
                     _number(row.get('power_w'), ' W'), _number(row.get('cadence_rpm'), ' rpm'))
                    for row in segments], font)

        if video_cycle_report:
            alignment = video_cycle_report.get('alignment') or {}
            sync = video_cycle_report.get('sync') or {}
            methods = {'pedal_count': '以踏板圈數自動對齊', 'video_creation_time': '以影片建立時間粗略對齊', 'manual': '手動對齊'}
            confidence = {'high': '高', 'medium': '中', 'low': '低', 'user': '手動'}
            uncertainty = alignment.get('uncertainty_s')
            measured = sync.get('angle_source') == 'measured'
            _lines(pdf, '影片踩踏角度 EMG 分析', [
                '影片追蹤側踩踏角度：' + (
                    f"由影片量測，每圈最低點定為 180°，中間依腳踝繞曲柄的實際位置（最低點一致性 ±{_number(sync.get('crank_bdc_sd_deg'), '°', 0)}）。"
                    if measured else '依時間比例估計（影片軌跡無法量測）。'),
                '每條肌肉使用同側腳的角度（0° 為最高點，180° 為最低點）。同一時間，左右腳角度相差 180°。',
                f"完整週期：{_text(sync.get('valid_cycles'))}；EMG 實際取樣率：{_number(sync.get('fs_real_hz'), ' Hz', 2)}",
                f"對齊：{methods.get(alignment.get('method'), _text(alignment.get('method')))}"
                f"（可信度{confidence.get(alignment.get('confidence'), _text(alignment.get('confidence')))}"
                + (f"，模型估計時間不確定度約 ±{uncertainty * 1000:.0f} ms，未經獨立同步訊號驗證" if isinstance(uncertainty, (int, float)) else '')
                + ('，相鄰一圈仍可能錯配' if alignment.get('method') == 'pedal_count' and alignment.get('confidence') == 'medium' else '') + '）',
                '活化區間：平均曲線高於「最低值 + 20% 振幅」的最長連續角度範圍。',
            ], font)
            rows = video_cycle_report.get('summary') or []

            def _window(row, suffix):
                onset = _number(row.get(f'active_onset_deg{suffix}'), digits=0)
                offset = _number(row.get(f'active_offset_deg{suffix}'), digits=0)
                return '—' if '—' in (onset, offset) else f"{onset}°–{offset}°"

            if rows:
                _table(pdf, '影片週期肌肉比較',
                       ['肌肉', '前段 RMS', '後段 RMS', 'RMS 變化', 'MDF 變化', '活化區間 前段', '活化區間 後段'],
                       [(row.get('location_zh') or row.get('channel_label'),
                         _number(row.get('rms_mv_start'), ' mV', 3),
                         _number(row.get('rms_mv_end'), ' mV', 3),
                         _number(row.get('rms_change_percent'), ' %', 2),
                         _number(row.get('mdf_change_hz'), ' Hz', 2),
                         _window(row, '_start'), _window(row, '_end')) for row in rows],
                       font, widths=[.2, .12, .12, .12, .12, .16, .16])
            cycle_rows = video_cycle_report.get('cycles') or []
            _plot_pages(pdf, '影片週期 RMS',
                        [(name, _points([row for row in cycle_rows if row.get('channel') == name], 'rms_mv'), '#176b62')
                         for name in sorted({row.get('channel') for row in cycle_rows if row.get('channel')})],
                        font, unit='mV')
            _video_phase_figures(pdf, video_cycle_report.get('profiles') or [], font)
        else:
            _lines(pdf, '影片週期 EMG 分析', [angle_error or '需要先在影片頁完成踩踏週期偵測與 EMG 對齊，才能加入影片週期分析。'], font)

        if analysis.get('warnings'):
            _lines(pdf, '資料品質提示', list(analysis['warnings']), font)

        raw_files = files or []
        _table(pdf, '原始資料概況', ['來源', '檔名', '大小'],
               [(item.get('kind'), item.get('filename'), f"{item.get('size', 0) / 1024:.1f} KB")
                for item in raw_files] or [('資料庫紀錄', '未另外保存 CSV；請於網站查看資料庫分析', '—')],
               font, widths=[.18, .64, .18])
    return output.getvalue()
