from __future__ import annotations
import csv
import math
import sys
import time
from dataclasses import asdict
from collections import deque
from datetime import datetime
from pathlib import Path
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, QSettings, QStandardPaths, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPalette
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSpinBox,QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget, QInputDialog,
      QTableWidget, QTableWidgetItem, QHeaderView, QDoubleSpinBox, QToolButton, QStyle, QGraphicsProxyWidget, QSizePolicy,)
from pipeline.collection import CollectionInfoRecorder, SubjectInfo, analysisOutputPath, infoOutputPath
from .body_map import BodyMapPanel
from pipeline.emg.sensor_mapping import (SensorMapping, duplicateMappingSlots, loadMappings, saveMappings, matchesCsvColumn, recordingChannelSides)
from pipeline.emg.trigno import CHANNEL_COUNT, SAMPLE_RATE
from pipeline.emg.baseline import BaselineManager, BaselineRecord, CalibrationSession, EMGPreprocessor, FilterSettings, RMSFeatureExtractor, load_raw_emg_csv
from pipeline.emg.workers import ConnectionWorker, StreamWorker
from pipeline.resistance.recording import TrainerCsvRecorder, trainerOutputPath
from pipeline.resistance.trainer import BikeTelemetry, NumericRange, TrainerWorker
from pipeline.pedal.recording import PedalCsvRecorder, pedalOutputPath
from pipeline.pedal.analysis import analyze_pedal_records, pedal_analysis_lines, pedal_summary_lines, summarize_pedal_records
from pipeline.pedal.worker import PedalWorker
from pipeline.pedal.fit_export import exportPedalFit
from pipeline.pedal.csv_import import is_calibrated_angle_csv, load_pedal_csv
from pipeline.pedal.angle_emg import (AngleSettings, _angles, analysis_summary_text, analyze_angle_emg,export_angle_emg, phase_intensities)
from pipeline.cycling_bluetooth import CyclingDeviceScanWorker
from pipeline.gopro import GoProCommandWorker, GoProDownloadWorker, GoProMediaListWorker, GoProResult, GoProWifiConnectWorker
from .theme import FluentThemeManager
from pipeline.session_analysis import (add_point, analyze, compare_rms, load_session, new_session, peak_envelope, save_session)
from pipeline.session_compare import compare_sessions
from pipeline.storage_db import SecondAggregator, prefixed_id
# Model B:收集端不連資料庫，改用 HTTP 上傳到網站伺服器
from pipeline.uploader import UploadConfig, UploadError, new_capture_id
from pipeline.upload_worker import UploadWriter
from pipeline.reporting import export_report

COLORS = (
    "#1684d7", "#e95f54", "#7e57c2", "#00897b",
    "#f39c12", "#5c6bc0", "#43a047", "#c2185b",
    "#00a6a6", "#d1495b", "#725ac1", "#6b8e23",
    "#d97706", "#0077b6", "#9d4edd", "#e76f51",
)
MAPPING_PATH = Path(__file__).resolve().parents[1] / "sensor_mapping.json"

class AngleAnalysisWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)
    def __init__(self, emg_path: Path, pedal_path: Path, sides: dict[str, str],
                 settings: AngleSettings, side_source: str) -> None:
        super().__init__()
        self.emg_path, self.pedal_path, self.sides, self.settings = emg_path, pedal_path, sides, settings
        self.side_source = side_source
    def run(self) -> None:
        try:
            result = analyze_angle_emg(self.emg_path, self.pedal_path, self.sides, self.settings)
            result["sync"]["side_source"] = self.side_source
            self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))

class AngleExportWorker(QThread):
    completed = Signal(str)
    failed = Signal(str)
    def __init__(self, result: dict, directory: Path, include_raw: bool) -> None:
        super().__init__()
        self.result, self.directory, self.include_raw = result, directory, include_raw
    def run(self) -> None:
        try:
            export_angle_emg(self.result, self.directory, self.include_raw)
            self.completed.emit(str(self.directory))
        except Exception as exc:
            self.failed.emit(str(exc))


class PolarAngleProfileWidget(QWidget):
    """Read-only polar view of early and late EMG activation by pedal angle."""

    def __init__(self, title: str, start_angles, start_values, end_angles, end_values, parent=None) -> None:
        super().__init__(parent)
        self.title = title
        self.start_angles = np.asarray(start_angles, dtype=float)
        self.start_values = np.asarray(start_values, dtype=float)
        self.end_angles = np.asarray(end_angles, dtype=float)
        self.end_values = np.asarray(end_values, dtype=float)
        self.setMinimumSize(280, 280)
        self.setAccessibleName(f"圓形踩踏角度圖：{title}")

    @staticmethod
    def _point(center: QPointF, radius: float, angle: float, value: float) -> QPointF:
        theta = np.deg2rad(angle)
        scale = max(0.0, min(1.0, value / 100.0))
        return QPointF(center.x() + radius * scale * np.sin(theta),
                       center.y() - radius * scale * np.cos(theta))

    def _draw_curve(self, painter: QPainter, center: QPointF, radius: float,
                    angles: np.ndarray, values: np.ndarray, color: str) -> None:
        if len(angles) == 0:
            return
        path = QPainterPath()
        valid_points = [self._point(center, radius, angle, value)
                        for angle, value in zip(angles, values, strict=False)
                        if np.isfinite(value)]
        if len(valid_points) < 2:
            return
        path.moveTo(valid_points[0])
        for point in valid_points[1:]:
            path.lineTo(point)
        path.lineTo(valid_points[0])
        painter.setPen(QPen(QColor(color), 2.2))
        painter.drawPath(path)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        background = self.palette().color(QPalette.ColorRole.Base)
        text = self.palette().color(QPalette.ColorRole.Text)
        muted = self.palette().color(QPalette.ColorRole.Mid)
        painter.fillRect(self.rect(), background)

        title_rect = self.rect().adjusted(10, 8, -10, 0)
        painter.setPen(text)
        title_font = QFont(self.font())
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         self.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideRight, title_rect.width()))

        bounds = self.rect().adjusted(28, 38, -28, -30)
        radius = max(10.0, min(bounds.width(), bounds.height()) / 2.0 - 12.0)
        center = QPointF(bounds.center().x(), bounds.center().y())
        painter.setPen(QPen(muted, 1))
        for fraction, label in ((.25, "25"), (.5, "50"), (.75, "75"), (1.0, "100")):
            painter.drawEllipse(center, radius * fraction, radius * fraction)
            painter.drawText(QPointF(center.x() + 4, center.y() - radius * fraction + 12), label)
        for angle in range(0, 360, 45):
            theta = np.deg2rad(angle)
            outer = QPointF(center.x() + radius * np.sin(theta), center.y() - radius * np.cos(theta))
            painter.drawLine(center, outer)
            label_point = QPointF(center.x() + (radius + 14) * np.sin(theta),
                                  center.y() - (radius + 14) * np.cos(theta))
            label_rect = QRectF(label_point.x() - 16, label_point.y() - 9, 32, 18)
            painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, f"{angle}°")
        self._draw_curve(painter, center, radius, self.start_angles, self.start_values, "#1684d7")
        self._draw_curve(painter, center, radius, self.end_angles, self.end_values, "#d13438")
        painter.setPen(QPen(QColor("#1684d7"), 3))
        painter.drawLine(10, self.height() - 13, 26, self.height() - 13)
        painter.setPen(text)
        painter.drawText(31, self.height() - 8, "前段")
        painter.setPen(QPen(QColor("#d13438"), 3))
        painter.drawLine(76, self.height() - 13, 92, self.height() - 13)
        painter.setPen(text)
        painter.drawText(97, self.height() - 8, "後段")

class EMGAnalysisImportWorker(QThread):
    completed = Signal(object, str)
    failed = Signal(str)
    def __init__(self, path: Path, mappings: list[SensorMapping], baselines: dict,subject: dict, settings: FilterSettings) -> None:
        super().__init__()
        self.path = path
        self.mappings = mappings
        self.baselines = baselines
        self.subject = subject
        self.settings = settings

    def run(self) -> None:
        try:
            times, columns, sample_rate = load_raw_emg_csv(self.path, limit_seconds=None)
            channel_columns: list[tuple[int, str]] = []
            for channel, mapping in enumerate(self.mappings):
                header = next((name for name in columns if matchesCsvColumn(mapping, name)), None)
                if header is not None:
                    channel_columns.append((channel, header))
            if not channel_columns:
                raise ValueError("CSV does not contain a mapped EMG channel.")

            session = new_session(self.subject, self.baselines, sample_rate)
            session["filter"] = asdict(self.settings)
            session["raw_files"] = {"emg": self.path.name}
            session["channels"] = {
                str(channel + 1): {"mapping_name": f"{mapping.english_name.strip()}|{mapping.abbreviation.strip()}",
                                   "label": mapping.chinese_name,
                                   "sensor_serial": "Imported CSV"}
                for channel, mapping in ((channel, self.mappings[channel]) for channel, _ in channel_columns)
            }
            frames = np.column_stack([columns[header] for _, header in channel_columns])
            preprocessor = EMGPreprocessor(len(channel_columns), sample_rate, self.settings)
            extractor = RMSFeatureExtractor(len(channel_columns), sample_rate)
            update_samples = max(1, round(sample_rate * 0.2))
            for start in range(0, len(frames), update_samples):
                end = min(len(frames), start + update_samples)
                rms_values = extractor.add(preprocessor.process(frames[start:end]))
                for compact_channel, (channel, _header) in enumerate(channel_columns):
                    mapping = self.mappings[channel]
                    record = self.baselines.get(str(channel + 1))
                    mapping_name = f"{mapping.english_name.strip()}|{mapping.abbreviation.strip()}"
                    compatible = bool(record and record.get("mapping_name") == mapping_name
                                      and abs(float(record.get("sample_rate_hz", 0)) - sample_rate) <= 0.01
                                      and record.get("filter") == asdict(self.settings))
                    comparison = compare_rms(rms_values.get(compact_channel),
                                             record.get("rms_mv") if compatible else None)
                    if record is not None and not compatible:
                        comparison["quality"] = "基準不相容"
                    add_point(session, "emg", {
                        "time_s": float(times[end - 1]), "slot": channel + 1,
                        "rms_mv": rms_values.get(compact_channel), **comparison,})
            self.completed.emit(session, str(self.path))
        except (OSError, ValueError, TypeError) as exc:
            self.failed.emit(str(exc))

def baselineSettingsPath() -> Path:
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    return Path(location) / "emg_baseline_settings.json"

class SensorLegendToggle(QWidget):
    toggled = Signal(bool)
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = False
        self.setCursor(Qt.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)
        self.title = QLabel(objectName="sensorLegendTitle")
        self.english = QLabel(objectName="sensorLegendEnglish")
        for label in (self.title, self.english):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        layout.addWidget(self.title)
        layout.addWidget(self.english)

    def setLabels(self, title: str, english: str) -> None:
        self.title.setText(title)
        self.english.setText(english)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool) -> None:
        checked = bool(checked)
        if checked == self._checked:
            return
        self._checked = checked
        self.toggled.emit(checked)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.setChecked(not self._checked)
            event.accept()
            return
        super().mousePressEvent(event)


class PowerBalanceRing(QWidget):
    def __init__(self, side: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.side = side
        self.balance: float | None = None
        self.power_w: float | None = None
        self.active_color = QColor("#107c10")
        self.track_color = QColor("#d1d1d1")
        self.text_color = QColor("#242424")
        # Keep the summary visual compact while retaining enough space for
        # the power and balance labels at normal desktop text scaling.
        self.setMinimumSize(145, 170)
        self.setMaximumSize(165, 185)
        self.setAccessibleName(f"{side}腳估計功率與平衡")

    def setValues(self, balance: float | None, power_w: float | None) -> None:
        self.balance = balance if balance is not None and 0 <= balance <= 100 else None
        self.power_w = power_w
        if self.balance is None or self.power_w is None:
            self.setAccessibleDescription("沒有有效的左右平衡資料。")
        else:
            self.setAccessibleDescription(f"平均估計功率 {self.power_w:.1f} W，平衡 {self.balance:.1f}%。")
        self.update()

    def setThemeColors(self, active: str, track: str, text: str) -> None:
        self.active_color = QColor(active)
        self.track_color = QColor(track)
        self.text_color = QColor(text)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        content = self.rect().adjusted(12, 12, -12, -12)
        diameter = min(content.width(), content.height())
        ring = QRectF(content.center().x() - diameter / 2, content.center().y() - diameter / 2,diameter, diameter,)
        pen = QPen(self.track_color, 18)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(ring)
        if self.balance is not None:
            pen.setColor(self.active_color)
            painter.setPen(pen)
            painter.drawArc(ring, 90 * 16, -round(self.balance * 3.6 * 16))
        painter.setPen(self.text_color)
        def label_rect(ratio: float) -> QRectF:
            return QRectF(ring.left(), ring.top() + diameter * ratio, diameter, 19)
        painter.drawText(label_rect(.20), Qt.AlignmentFlag.AlignHCenter, self.side)
        power_text = "--" if self.power_w is None else f"{self.power_w:.1f} W"
        painter.drawText(label_rect(.42), Qt.AlignmentFlag.AlignHCenter, power_text)
        balance_text = "無有效資料" if self.balance is None else f"平衡 {self.balance:.1f}%"
        painter.drawText(label_rect(.64), Qt.AlignmentFlag.AlignHCenter, balance_text)

class MappingEditorDialog(QDialog):
    def __init__(self, mappings: list[SensorMapping], active_slots: set[int], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("編輯感測器／肌肉對應")
        self.resize(760, 650)
        layout = QVBoxLayout(self)
        column_widths = (32, 55, 200, 200, 200)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(5)
        grid.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for column, title in enumerate(("Slot", "狀態", "中文肌肉名稱", "English EMG name", "縮寫")):
            label = QLabel(title, objectName="editorHeader")
            label.setFixedWidth(column_widths[column])
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(label, 0, column)
        self.edits: list[tuple[QLineEdit, QLineEdit, QLineEdit]] = []
        for row, mapping in enumerate(mappings, start=1):
            slot = QLabel(f"S{mapping.slot:02d}")
            slot.setFixedWidth(column_widths[0])
            slot.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(slot, row, 0)
            state = QLabel("● 啟用" if mapping.slot in active_slots else "未啟用")
            state.setFixedWidth(column_widths[1])
            state.setAlignment(Qt.AlignmentFlag.AlignCenter)
            state.setStyleSheet("color: #16a34a; font-weight: 700;" if mapping.slot in active_slots else "color: #94a3b8;")
            grid.addWidget(state, row, 1)
            chinese, english, abbreviation = QLineEdit(mapping.chinese_name), QLineEdit(mapping.english_name), QLineEdit(mapping.abbreviation)
            for edit, width in zip((chinese, english, abbreviation), column_widths[2:], strict=True):
                edit.setFixedWidth(width)
                edit.setFixedHeight(28)
                edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(chinese, row, 2)
            grid.addWidget(english, row, 3)
            grid.addWidget(abbreviation, row, 4)
            self.edits.append((chinese, english, abbreviation))
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Save)
        buttons.button(QDialogButtonBox.Save).setText("儲存並套用")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


    def mappings(self) -> list[SensorMapping]:
        return [
            SensorMapping(slot, chinese.text().strip(), english.text().strip(), abbreviation.text().strip())
            for slot, (chinese, english, abbreviation) in enumerate(self.edits, 1) ]

    def accept(self) -> None:
        duplicates = duplicateMappingSlots(self.mappings())
        if duplicates:
            conflicts = "\n".join(f"{muscle.title()} ({side.upper() or '?' }): "+ ", ".join(f"S{slot:02d}" for slot in slots)
                for (muscle, side), slots in duplicates.items())
            QMessageBox.warning(self,"重複肌肉對應","同一側的同一肌肉只能對應一個感測器：\n" + conflicts,)
            return
        super().accept()


class BaselineSettingsDialog(QDialog):
    """Show saved baseline RMS values and configure deviation thresholds."""

    def __init__(self, mappings: list[SensorMapping], manager: BaselineManager,
                 settings: FilterSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("基準值與判定設定")
        self.resize(840, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        description_row = QHBoxLayout()
        description_row.addWidget(QLabel("顯示此電腦已儲存的基準 RMS；尚未匯入或量測的肌肉會顯示「--」。",
                                         objectName="muted"), 1)
        self.import_source: str | None = None
        database_button = QPushButton("從資料庫選擇基準")
        FluentThemeManager.set_property(database_button, "fluentAppearance", "primary")
        database_button.clicked.connect(lambda: self.request_import("database"))
        description_row.addWidget(database_button)
        import_button = QPushButton("匯入基準 CSV")
        import_button.clicked.connect(lambda: self.request_import("csv"))
        description_row.addWidget(import_button)
        layout.addLayout(description_row)

        self.table = QTableWidget(0, 6)
        table = self.table
        table.setHorizontalHeaderLabels(("肌肉／側別", "基準 RMS", "來源", "取樣率", "濾波", "狀態"))
        table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked | QTableWidget.EditTrigger.EditKeyPressed)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        rows = [mapping for mapping in mappings
                if mapping.english_name.strip().casefold() != "unassigned"
                or mapping.slot in manager.records]
        self._row_slots = []
        self._initial_baselines: dict[int, float | None] = {}
        table.setRowCount(len(rows))
        for row, mapping in enumerate(rows):
            self._row_slots.append(mapping.slot)
            record = manager.records.get(mapping.slot)
            self._initial_baselines[mapping.slot] = record.rms_mv if record is not None else None
            identity = f"{mapping.english_name.strip()}|{mapping.abbreviation.strip()}"
            if record is None:
                baseline, source, sample_rate, filter_text, status = "--", "--", "--", "--", "尚無基準"
            else:
                baseline = f"{record.rms_mv:.4f} mV"
                source = {"imported_csv": "匯入 CSV", "measured": "量測", "manual": "手動",
                          "database": "資料庫", "database_manual": "資料庫（人工確認）"}.get(
                    record.source, record.source)
                sample_rate = f"{record.sample_rate_hz:.1f} Hz"
                notch = record.filter.get("notch_hz")
                filter_text = (f"{record.filter.get('highpass_hz', '--')}–"
                               f"{record.filter.get('lowpass_hz', '--')} Hz"
                               + (f"；陷波 {notch:g} Hz" if notch else ""))
                if record.mapping_name != identity:
                    status = "肌肉對應已變更"
                elif record.filter != asdict(settings):
                    status = "濾波設定已變更"
                else:
                    status = "可用"
            values = (f"S{mapping.slot:02d} {mapping.chinese_name}（{mapping.abbreviation or mapping.english_name}）",
                      baseline, source, sample_rate, filter_text, status)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column != 1:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                else:
                    item.setToolTip("雙擊後可輸入新的基準 RMS（mV）。")
                table.setItem(row, column, item)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, table.columnCount()):
            table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(table, 1)

        threshold_frame = QFrame(objectName="panel")
        threshold_layout = QGridLayout(threshold_frame)
        threshold_layout.setContentsMargins(12, 10, 12, 10)
        threshold_layout.addWidget(QLabel("偏離判定", objectName="sectionTitle"), 0, 0, 1, 4)
        self.warning_spin = QDoubleSpinBox()
        self.warning_spin.setRange(0.1, 1000.0)
        self.warning_spin.setDecimals(1)
        self.warning_spin.setSuffix(" %")
        self.warning_spin.setValue(manager.warning_percent)
        self.focus_spin = QDoubleSpinBox()
        self.focus_spin.setRange(0.2, 1000.0)
        self.focus_spin.setDecimals(1)
        self.focus_spin.setSuffix(" %")
        self.focus_spin.setValue(manager.focus_percent)
        self.warning_spin.valueChanged.connect(self._update_focus_minimum)
        self._update_focus_minimum(self.warning_spin.value())
        threshold_row = QHBoxLayout()
        threshold_row.setSpacing(6)
        threshold_row.addWidget(QLabel("警告偏離"))
        threshold_row.addWidget(self.warning_spin)
        threshold_row.addSpacing(16)
        threshold_row.addWidget(QLabel("重點察看偏離"))
        threshold_row.addWidget(self.focus_spin)
        threshold_row.addStretch()
        threshold_layout.addLayout(threshold_row, 1, 0, 1, 4)
        threshold_layout.addWidget(QLabel("偏離提示固定啟用；偏離以目前 RMS 相對於基準 RMS 的百分比計算。", objectName="muted"),
                                   2, 0, 1, 4)
        layout.addWidget(threshold_frame)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("儲存設定")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_focus_minimum(self, warning: float) -> None:
        self.focus_spin.setMinimum(warning + 0.1)

    def request_import(self, source: str) -> None:
        self.import_source = source
        self.accept()

    def values(self) -> tuple[float, float]:
        return self.warning_spin.value(), self.focus_spin.value()

    def baseline_changes(self) -> dict[int, float]:
        changes: dict[int, float] = {}
        for row, slot in enumerate(self._row_slots):
            text = self.table.item(row, 1).text().replace("mV", "").strip()
            if text in {"", "--"}:
                continue
            try:
                value = float(text)
            except ValueError as exc:
                raise ValueError(f"S{slot:02d} 的基準 RMS 必須是數字。") from exc
            if not np.isfinite(value) or value <= 0:
                raise ValueError(f"S{slot:02d} 的基準 RMS 必須大於 0。")
            if value != self._initial_baselines[slot]:
                changes[slot] = value
        return changes

    def accept(self) -> None:
        try:
            self.baseline_changes()
        except ValueError as exc:
            QMessageBox.warning(self, "基準值格式無效", str(exc))
            return
        super().accept()


class PedalSummaryDialog(QDialog):
    def __init__(self, summary: dict[str, float | int | None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("本次騎乘摘要")
        self.resize(480, 310)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("本次踏板功率／踏頻資料", objectName="sectionTitle"))
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText("\n".join(pedal_summary_lines(summary)))
        layout.addWidget(details, 1)
        note = QLabel("左右功率由總功率與踏板回報的左右平衡估算，並非 Power Phase。", objectName="muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

