from __future__ import annotations

from .components import (
    AngleAnalysisWorker,
    AngleExportWorker,
    AngleSettings,
    COLORS,
    FluentThemeManager,
    Path,
    PolarAngleProfileWidget,
    QApplication,
    QCheckBox,
    QColor,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFont,
    QGridLayout,
    QLabel,
    QMessageBox,
    QRectF,
    QTableWidget,
    QTableWidgetItem,
    QTimer,
    QVBoxLayout,
    Qt,
    _angles,
    analysisOutputPath,
    analysis_summary_text,
    analyze,
    analyze_pedal_records,
    asdict,
    csv,
    datetime,
    export_report,
    is_calibrated_angle_csv,
    load_pedal_csv,
    new_session,
    np,
    peak_envelope,
    pedal_analysis_lines,
    pedal_summary_lines,
    pg,
    phase_intensities,
    recordingChannelSides,
    save_session,
    summarize_pedal_records,
    time,
)


class AnalysisMixin:

    def rideTime(self) -> float:
        return max(0.0, time.monotonic() - self.rideStartedAt)

    def beginRideAnalysis(self) -> None:
        """Reset every live-analysis view before a new collection begins."""
        self.saveDatabaseButton.setText("儲存並上傳")
        self.discardButton.setText("捨棄本次測試")
        self.summaryRecords = []
        self.latestPedalRecords = []
        self.summarySourceLabel.setText("分析資料：等待本次測試")
        self.refreshSummaryAnalysis()
        for history in self.histories:
            history.clear()
        self.rebuildPlots()
        self.sampleLabel.setText("0 samples")
        self.rideMuscleTable.setRowCount(0)
        self.rideStateLabel.setText("準備收集")
        FluentThemeManager.set_property(self.rideStateLabel, "fluentSeverity", "info")
        self.pendingAutoAngleAnalysis = False
        self.angleEmgPath = None
        self.anglePedalPath = None
        self.angleAnalysisResult = None
        self.updateAngleFileStatus()
        self.angleOverviewLabel.setText("本次收集完成後，會在這裡顯示肌電與踩踏相位聯合分析。")
        self.angleStatusLabel.setText("等待本次 EMG 與踏板資料完成收集。")
        self.angleComparisonTable.setRowCount(0)
        self.clearAngleReportTables()
        self.discardCurrentCollection = False
        self.databaseLastTestId = None
        self.databasePendingSave = None
        self.pendingBaselineRecords = None
        self.previousBaselineRecords = None
        self.currentTestDecision = None
        self.countdownStartedAt = None
        self.countdownStoppedAt = None
        self.countdownDeadline = None
        self.saveDatabaseButton.setEnabled(False)
        self.angleExportButton.setEnabled(False)
        self.exportReportButton.setEnabled(False)
        baselines = {str(slot): asdict(record) for slot, record in self.baselineManager.records.items()}
        self.rideSession = new_session(asdict(self.collectionSubject), baselines)
        self.rideSession["filter"] = asdict(self.filterSettings)
        self.rideSession["channels"] = {}
        self.rideSession["raw_files"] = {
            name: path.name for name, path in (("emg", self.collectionOutput),
                ("pedal", self.pedalOutput), ("trainer", self.trainerOutput))
            if path is not None and (name != "emg" or self.useEmgCheck.isChecked())}
        self.rideStartedAt = time.monotonic()
        self.lastEmgAnalysisAt = 0.0
        self.latestRideSession = self.rideSession
        self.collectedRideSession = self.rideSession
        self.currentSessionSummaryButton.setEnabled(True)
        self.refreshRideAnalysis()
        self.refreshComparison()
        # refreshRideAnalysis renders the empty live session too; reporting
        # remains unavailable until finishRideAnalysis has real test data.
        self.exportReportButton.setEnabled(False)

    def startAutomaticAngleAnalysis(self) -> None:
        if not self.pendingAutoAngleAnalysis:
            return
        if self.angleEmgPath is None or self.anglePedalPath is None:
            self.pendingAutoAngleAnalysis = False
            self.updateAngleFileStatus()
            return
        if self.angleAnalysisWorker is not None:
            self.angleStatusLabel.setText("前次相位聯合分析完成後，會分析新匯入的資料。")
            return
        self.pendingAutoAngleAnalysis = False
        self.updateAngleFileStatus()
        self.angleViews.setCurrentIndex(0)
        self.angleOverviewLabel.setText("正在分析 EMG 與踏板角度…")
        self.runAngleAnalysis()

    def queueAngleAnalysis(self) -> None:
        if self.angleEmgPath is not None and self.anglePedalPath is not None:
            self.pendingAutoAngleAnalysis = True
            QTimer.singleShot(0, self.startAutomaticAngleAnalysis)

    def finishRideAnalysis(self) -> None:
        session, self.rideSession = self.rideSession, None
        if session is None:
            return
        if self.discardCurrentCollection:
            self.finalizeDiscardedTest(active_database_writer=True)
            return
        result = analyze(session)
        self.finishDatabaseRecording(result)
        self.latestRideSession = session
        self.collectedRideSession = session
        self.angleEmgPath = self.collectionOutput if self.collectionOutput and self.collectionOutput.is_file() else None
        self.anglePedalPath = self.pedalOutput if self.pedalOutput and self.pedalOutput.is_file() else None
        self.updateAngleFileStatus()
        if self.collectionOutput:
            path = analysisOutputPath(self.collectionOutput)
            try:
                session["aligned_1s"] = result["aligned"]
                save_session(path, session)
                self.appendLog(f"騎乘分析已保存：{path.name}")
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "無法保存分析", str(exc))
        self.refreshRideAnalysis()
        self.refreshComparison()
        if self.angleEmgPath is not None and self.anglePedalPath is not None and not self.collectionError:
            self.pendingAutoAngleAnalysis = True
            self.startAutomaticAngleAnalysis()
        elif self.collectionError:
            self.angleStatusLabel.setText(f"本次收集有錯誤，未啟動相位聯合分析：{self.collectionError}")
        elif self.angleEmgPath is None or self.anglePedalPath is None:
            self.angleStatusLabel.setText("本次沒有完整的 EMG 與踏板 CSV，無法產生肌電與踩踏相位聯合分析。")

    def requestDiscardCurrentTest(self) -> None:
        """Ask before permanently deleting the current collection and its database rows."""
        if self.currentTestDecision in {"saving", "saved", "discarded"}:
            return
        if self.pendingBaselineRecords is not None and self.streamWorker is None:
            choice = QMessageBox.question(
                self, "捨棄基準測量", "捨棄本次 20 秒基準，恢復測量前的基準值？",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Discard:
                return
            self.baselineManager.records = dict(self.previousBaselineRecords or {})
            try:
                # 讓本地設定檔同步回復到測量前；捨棄不上傳就不在本地留下痕跡。
                self.baselineManager.save()
            except OSError as exc:
                self.appendLog(f"捨棄基準時無法更新本地設定檔：{exc}")
            self.pendingBaselineRecords = None
            self.previousBaselineRecords = None
            self.decisionBeforeCalibration = None
            self.databasePendingSave = None
            self.currentTestDecision = "discarded"
            self.saveDatabaseButton.setEnabled(False)
            self.discardButton.setEnabled(False)
            self.removeCurrentCollectionFiles()
            self.calibrationLabel.setText("本次基準測量已捨棄")
            self.updateSensorRows()
            return
        has_current_test = self.rideSession is not None or self.collectedRideSession is not None
        if not has_current_test:
            QMessageBox.information(self, "捨棄本次測試", "目前沒有可捨棄的本次測試。")
            return
        if self.databaseWriter is not None and self.databaseWriter.isRunning():
            QMessageBox.information(self, "資料庫儲存中", "請等待儲存完成，再決定是否捨棄。")
            return
        choice = QMessageBox.question(
            self, "捨棄本次測試",
            "將刪除本次測試的 EMG、踏板、阻力計、資訊與分析檔，並刪除資料庫中的同次測試資料。\n\n此操作無法復原，是否繼續？",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice != QMessageBox.StandardButton.Discard:
            return
        self.currentTestDecision = "discarded"
        if self.rideSession is not None:
            self.discardCurrentCollection = True
            self.discardButton.setEnabled(False)
            self.stopStream()
            return
        self.finalizeDiscardedTest(active_database_writer=False)

    def finalizeDiscardedTest(self, active_database_writer: bool) -> None:
        """Clear the rejected session only after all recorders have stopped."""
        self.discardDatabaseRecording(active_database_writer)
        removed, failures = self.removeCurrentCollectionFiles()
        self.discardCurrentCollection = False
        self.currentTestDecision = "discarded"
        self.rideSession = None
        self.latestRideSession = None
        self.collectedRideSession = None
        self.latestPedalRecords = []
        self.summaryRecords = []
        self.angleEmgPath = None
        self.anglePedalPath = None
        self.angleAnalysisResult = None
        self.pendingAutoAngleAnalysis = False
        self.angleExportButton.setEnabled(False)
        self.updateAngleFileStatus()
        self.currentSessionSummaryButton.setEnabled(False)
        self.exportReportButton.setEnabled(False)
        self.rideMuscleTable.setRowCount(0)
        self.rideStateLabel.setText("本次測試已捨棄")
        FluentThemeManager.set_property(self.rideStateLabel, "fluentSeverity", "warning")
        self.summarySourceLabel.setText("本次測試已捨棄，未保留分析資料")
        self.refreshSummaryAnalysis()
        self.refreshComparison()
        self.saveDatabaseButton.setEnabled(False)
        self.discardButton.setEnabled(False)
        detail = f"已刪除 {removed} 個檔案" if removed else "沒有需要刪除的檔案"
        if failures:
            detail += f"；{len(failures)} 個檔案無法刪除"
        self.appendLog(f"本次測試已捨棄：{detail}")
        if failures:
            QMessageBox.warning(self, "部分檔案未刪除", "\n".join(failures))

    def removeCurrentCollectionFiles(self) -> tuple[int, list[str]]:
        """Delete only files derived from this collection's exact output names."""
        paths = {path for path in (self.collectionOutput, self.infoOutput, self.trainerOutput, self.pedalOutput) if path}
        if self.collectionOutput:
            paths.add(analysisOutputPath(self.collectionOutput))
        if self.pedalOutput:
            paths.add(self.pedalOutput.with_suffix(".fit"))
        removed, failures = 0, []
        for path in paths:
            try:
                if path.is_file():
                    path.unlink()
                    removed += 1
            except OSError as exc:
                failures.append(f"{path.name}：{exc}")
        return removed, failures

    def refreshLiveRideSummary(self) -> None:
        if self.rideSession is None:
            return
        if self.tabs.currentWidget() is self.summaryTab:
            if self.summaryTabs.currentIndex() == 0:
                self.refreshRideAnalysis()
            elif self.summaryTabs.currentIndex() == 1 and self.pedalRecorder is not None and self.pedalSummarySource == "current":
                if len(self.summaryRecords) != len(self.pedalRecorder.records):
                    self.summaryRecords = list(self.pedalRecorder.records)
                    self.refreshSummaryAnalysis()
        elif self.tabs.currentWidget() is self.comparisonTab and self.referenceRideSession is not None:
            self.refreshComparison()

    def refreshRideAnalysis(self) -> None:
        session = self.rideSession or self.latestRideSession
        if session is None:
            return
        normalized = False
        result = analyze(session, normalized)
        self.rideEmptyLabel.hide()
        self.rideMuscleTable.setRowCount(len(result["emg"]))
        for row, (slot, data) in enumerate(result["emg"].items()):
            channel = session.get("channels", {}).get(slot, {})
            label = f"S{int(slot):02d} {channel.get('label') or channel.get('mapping_name') or ''}"
            def fmt(value, suffix="", digits=3):
                return "--" if value is None else f"{value:.{digits}f}{suffix}"
            compare_value = fmt(data["comparison"]["mean"], " 倍" if normalized else " mV")
            phase = f"{fmt(data['early_rms_mv'])} → {fmt(data['late_rms_mv'])} mV"
            status = "、".join(data["quality"]) or "有效"
            for column, value in enumerate((label, fmt(data["rms_mv"]["mean"], " mV"),
                                            fmt(data["rms_mv"]["max"], " mV"), compare_value, phase, status)):
                self.rideMuscleTable.setItem(row, column, QTableWidgetItem(value))
        self.summaryMetricValues["duration"].setText(f"{result['duration_s']:.0f}")
        self.summaryMetricValues["muscles"].setText(str(sum(item["rms_mv"]["count"] > 0 for item in result["emg"].values())))
        self.rideStateLabel.setText("收集中" if self.rideSession is not None else "分析完成")
        FluentThemeManager.set_property(self.rideStateLabel, "fluentSeverity", "info" if self.rideSession is not None else "success")
        self.exportReportButton.setEnabled(True)
        for plot in (self.rmsAverageBarPlot, self.rmsPeakBarPlot, self.emgEnvelopePlot):
            plot.clear()
        bar_positions, average_heights, peak_heights, brushes, ticks = [], [], [], [], []
        for index, slot in enumerate(sorted(result["emg"], key=lambda value: int(value))):
            data = result["emg"][slot]["rms_mv"]
            if data["mean"] is not None:
                color = COLORS[(int(slot) - 1) % len(COLORS)]
                bar_positions.append(index)
                average_heights.append(data["mean"])
                peak_heights.append(data["max"] or 0.0)
                brushes.append(pg.mkBrush(color))
                ticks.append((index, f"S{int(slot):02d}"))
        if bar_positions:
            self.rmsAverageBarPlot.addItem(pg.BarGraphItem(
                x=bar_positions, height=average_heights, width=0.68, brushes=brushes))
            self.rmsPeakBarPlot.addItem(pg.BarGraphItem(
                x=bar_positions, height=peak_heights, width=0.68, brushes=brushes))
            tokens = (FluentThemeManager.DARK if QApplication.instance().styleHints().colorScheme().name == "Dark"
                      else FluentThemeManager.LIGHT)
            for plot, values in ((self.rmsAverageBarPlot, average_heights),
                                 (self.rmsPeakBarPlot, peak_heights)):
                for position, value in zip(bar_positions, values):
                    label = pg.TextItem(f"{value:.3f}", color=tokens["text_primary"], anchor=(0.5, 1.0))
                    plot.addItem(label)
                    label.setPos(position, value)
            self.rmsAverageBarPlot.getAxis("bottom").setTicks([ticks])
            self.rmsPeakBarPlot.getAxis("bottom").setTicks([ticks])
            self.rmsAverageBarPlot.setXRange(-0.65, len(bar_positions) - 0.35, padding=0)
            self.rmsPeakBarPlot.setXRange(-0.65, len(bar_positions) - 0.35, padding=0)
        previous_slot = self.envelopeMuscleCombo.currentData()
        self.envelopeMuscleCombo.blockSignals(True)
        self.envelopeMuscleCombo.clear()
        for slot in sorted(result["emg"], key=lambda value: int(value)):
            channel = session.get("channels", {}).get(slot, {})
            label = channel.get("label") or channel.get("mapping_name") or ""
            self.envelopeMuscleCombo.addItem(f"S{int(slot):02d} {label}", slot)
        selected_index = self.envelopeMuscleCombo.findData(previous_slot)
        self.envelopeMuscleCombo.setCurrentIndex(selected_index if selected_index >= 0 else 0)
        self.envelopeMuscleCombo.setEnabled(self.envelopeMuscleCombo.count() > 0)
        self.envelopeMuscleCombo.blockSignals(False)
        selected_slot = self.envelopeMuscleCombo.currentData()
        self.emgEnvelopePlot.setTitle(f"EMG RMS Peak 包絡線（每 1 秒最高值）— {self.envelopeMuscleCombo.currentText()}"
            if selected_slot is not None else "EMG RMS Peak 包絡線（每 1 秒最高值）")
        if selected_slot is not None:
            slot = str(selected_slot)
            rows = [row for row in session["emg"] if str(row.get("slot")) == slot]
            offset = result["emg_trainer_offset_s"]
            envelope = peak_envelope(rows)
            if envelope:
                stride = max(1, len(envelope) // 2000)
                self.emgEnvelopePlot.plot([point[0] + offset for point in envelope[::stride]],[point[1] for point in envelope[::stride]],
                    pen=pg.mkPen(COLORS[(int(slot) - 1) % len(COLORS)], width=2),name=f"S{int(slot):02d}",)

    def openAngleAnalysisSettings(self) -> None:
        """Edit the settings used by the next automatic angle analysis."""
        dialog = QDialog(self)
        dialog.setWindowTitle("踩踏角度分析設定")
        dialog.setMinimumWidth(520)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.addWidget(QLabel(
            "設定會套用到下一次自動分析；已有 EMG 與踏板資料時，儲存後會自動重新分析。",
            objectName="muted",
        ))

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        automatic_range = QCheckBox("自動選取前後段比較時間")
        has_legacy_ranges = (self.settings.contains("angle/start0")
                             and not self.settings.contains("angle/automatic_range"))
        automatic_range.setChecked(
            str(self.settings.value("angle/automatic_range", not has_legacy_ranges)).lower() == "true"
        )
        automatic_range.setToolTip("依 EMG 與踏板共同資料長度選取開頭與結尾的分析時段。")
        form.addWidget(automatic_range, 0, 0, 1, 4)

        range_spins: list[QDoubleSpinBox] = []
        for row, (label, start_key, end_key, defaults) in enumerate((
            ("前段比較時間", "angle/start0", "angle/start1", (5.0, 65.0)),
            ("後段比較時間", "angle/end0", "angle/end1", (240.0, 300.0)),
        ), start=1):
            first = QDoubleSpinBox()
            second = QDoubleSpinBox()
            for spin, key, default in ((first, start_key, defaults[0]), (second, end_key, defaults[1])):
                spin.setRange(0.0, 100000.0)
                spin.setDecimals(2)
                spin.setSuffix(" 秒")
                spin.setValue(float(self.settings.value(key, default)))
                range_spins.append(spin)
            form.addWidget(QLabel(label), row, 0)
            form.addWidget(first, row, 1)
            form.addWidget(QLabel("至"), row, 2)
            form.addWidget(second, row, 3)

        auto_scale = QCheckBox("自動校正 EMG 時鐘比例")
        auto_scale.setChecked(str(self.settings.value("angle/auto_scale", "true")).lower() == "true")
        scale = QDoubleSpinBox()
        scale.setRange(0.8, 1.2)
        scale.setDecimals(5)
        scale.setSingleStep(0.001)
        scale.setValue(float(self.settings.value("angle/scale", 1.0)))
        form.addWidget(auto_scale, 3, 0, 1, 2)
        form.addWidget(QLabel("手動比例"), 3, 2)
        form.addWidget(scale, 3, 3)

        auto_offset = QCheckBox("依典型角度估計起點偏移")
        auto_offset.setToolTip("僅適用已校正上死點的角度 CSV，且需要足夠一致的肌肉訊號。")
        auto_offset.setChecked(str(self.settings.value("angle/auto_offset", "false")).lower() == "true")
        offset = QDoubleSpinBox()
        offset.setRange(-30.0, 30.0)
        offset.setDecimals(3)
        offset.setSuffix(" 秒")
        offset.setValue(float(self.settings.value("angle/offset_s", 0.0)))
        form.addWidget(QLabel("起點偏移"), 4, 0)
        form.addWidget(offset, 4, 1)
        form.addWidget(auto_offset, 4, 2, 1, 2)
        layout.addLayout(form)

        def update_enabled() -> None:
            for spin in range_spins:
                spin.setEnabled(not automatic_range.isChecked())
            scale.setEnabled(not auto_scale.isChecked())
            offset.setEnabled(not auto_offset.isChecked())

        automatic_range.toggled.connect(update_enabled)
        auto_scale.toggled.connect(update_enabled)
        auto_offset.toggled.connect(update_enabled)
        update_enabled()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("儲存並套用")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        values = [spin.value() for spin in range_spins]
        try:
            if not automatic_range.isChecked():
                AngleSettings((values[0], values[1]), (values[2], values[3]),
                              scale=None if auto_scale.isChecked() else scale.value(),
                              offset_s=None if auto_offset.isChecked() else offset.value()).validate()
        except ValueError as exc:
            QMessageBox.warning(self, "角度分析設定無效", str(exc))
            return
        for key, value in zip(("start0", "start1", "end0", "end1"), values):
            self.settings.setValue(f"angle/{key}", value)
        self.settings.setValue("angle/automatic_range", automatic_range.isChecked())
        self.settings.setValue("angle/auto_scale", auto_scale.isChecked())
        self.settings.setValue("angle/scale", scale.value())
        self.settings.setValue("angle/auto_offset", auto_offset.isChecked())
        self.settings.setValue("angle/offset_s", offset.value())
        self.queueAngleAnalysis()

    def updateAngleFileStatus(self) -> None:
        emg = getattr(self, "angleEmgPath", None)
        pedal = getattr(self, "anglePedalPath", None)
        emg_name = emg.name if emg else "未匯入"
        pedal_name = pedal.name if pedal else "未匯入"
        self.summarySourceLabel.setText(f"分析資料：EMG {emg_name} ｜ 踏板 {pedal_name}")
        if emg and pedal:
            self.angleStatusLabel.setText("EMG 與踏板資料已備妥，正在準備自動分析。")
        elif emg:
            self.angleStatusLabel.setText("已匯入 EMG CSV；請在右上角匯入同次騎乘的踏板 CSV。")
        elif pedal:
            self.angleStatusLabel.setText("已選擇踏板 CSV；請使用右上角「匯入原始 EMG」。")
        else:
            self.angleStatusLabel.setText("請先用右上角匯入原始 EMG 與同次騎乘的踏板 CSV。")

    def runAngleAnalysis(self) -> None:
        if self.angleAnalysisWorker is not None:
            return
        emg = self.angleEmgPath
        pedal = self.anglePedalPath
        if emg is None or pedal is None:
            self.angleStatusLabel.setText("請先用右上角匯入原始 EMG 與踏板 CSV。")
            return
        try:
            with emg.open("r", encoding="utf-8-sig", newline="") as stream:
                headers = next(csv.reader(stream))
            sides, side_source = recordingChannelSides(emg, headers, self.mappings)
            if not sides:
                raise ValueError("沒有通道符合設定頁的肌肉側別對應；請檢查感測器名稱與 -L/-R 縮寫。")
            with pedal.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                time_column = "session_seconds" if "session_seconds" in (reader.fieldnames or ()) else "t_session_s"
                if time_column not in (reader.fieldnames or ()):
                    raise ValueError("踏板 CSV 沒有可用的騎乘時間欄位。")
                pedal_duration = max((float(row[time_column]) for row in reader), default=0.0)
            emg_rows = (self.collectedRideSession or self.latestRideSession or {}).get("emg", [])
            emg_duration = max((float(row["time_s"]) for row in emg_rows), default=pedal_duration)
            duration = min(pedal_duration, emg_duration)
            if duration < 35:
                raise ValueError("EMG／踏板共同資料不足 35 秒；請收集更多完整踩踏圈。")
            automatic_range = str(self.settings.value("angle/automatic_range", "true")).lower() == "true"
            if automatic_range:
                window = min(60.0, max(10.0, (duration - 5.0) / 3.0))
                start = (5.0, round(5.0 + window, 2))
                end = (round(duration - window, 2), round(duration, 2))
            else:
                start = (float(self.settings.value("angle/start0", 5.0)),
                         float(self.settings.value("angle/start1", 65.0)))
                end = (float(self.settings.value("angle/end0", 240.0)),
                       float(self.settings.value("angle/end1", 300.0)))
            auto_scale = str(self.settings.value("angle/auto_scale", "true")).lower() == "true"
            auto_offset = str(self.settings.value("angle/auto_offset", "false")).lower() == "true"
            settings = AngleSettings(
                start,
                end,
                scale=None if auto_scale else float(self.settings.value("angle/scale", 1.0)),
                offset_s=None if auto_offset else float(self.settings.value("angle/offset_s", 0.0)),
            )
            settings.validate()
        except (OSError, StopIteration, ValueError) as exc:
            self.angleStatusLabel.setText(f"無法分析：{exc}")
            self.angleOverviewLabel.setText(f"本次相位聯合分析未完成：{exc}")
            return
        self.angleAnalysisResult = None
        self.angleExportButton.setEnabled(False)
        self.angleStatusLabel.setText("正在背景分析原始 EMG 與踏板資料…")
        worker = AngleAnalysisWorker(emg, pedal, sides, settings, side_source)
        self.angleAnalysisWorker = worker
        worker.completed.connect(self.angleAnalysisCompleted)
        worker.failed.connect(self.angleAnalysisFailed)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(self.angleAnalysisFinished)
        worker.start()

    def angleAnalysisCompleted(self, result: dict) -> None:
        worker = self.angleAnalysisWorker
        if worker is None or worker.emg_path != self.angleEmgPath or worker.pedal_path != self.anglePedalPath:
            return
        self.angleAnalysisResult = result
        sync = result["sync"]
        if sync.get("shared_clock") is not None and sync["state"] == "自動校正（共用時鐘）":
            reference_quality = (f'｜共用時鐘擬合殘差 '
                                 f'{sync["shared_clock"]["residual_std_s"] * 1000:.0f} ms')
        elif sync["references"]:
            reference_quality = (f'｜{len(sync["references"])} 個參考通道，最佳殘差 '
                                 f'{sync["references"][0]["residual_std_s"] * 1000:.0f} ms')
        else:
            reference_quality = "｜無可用時鐘參考通道"
        self.angleStatusLabel.setText(
            f'{sync["state"]}｜時鐘比例 {sync["scale"]:.5f}｜起點偏移 {sync["offset_s"]:+.3f} 秒｜有效圈數 {sync["valid_cycles"]}｜'
            f'{sync["angle_label"]}{reference_quality}｜側別依據：{sync.get("side_source", "輸入設定")}。'
            f'每個通道以自身第 {result["settings"]["percentile"]:g} 百分位為參考；'
            "跨肌肉顏色不可解讀為出力排名。")
        self.angleOverviewLabel.setText(result.get("overview") or analysis_summary_text(result))
        self.angleCurvePlot.setLabel("bottom", sync["angle_label"], units="°")
        self.angleHeatPlot.setLabel("bottom", sync["angle_label"], units="°")
        summary, profiles = result["summary"], result["profiles"]
        self.angleMuscleCombo.blockSignals(True)
        self.angleMuscleCombo.clear()
        for entry in summary.itertuples():
            self.angleMuscleCombo.addItem(
                f"{entry.location_zh} ({entry.muscle}) · {entry.channel_label}", entry.channel
            )
        self.angleMuscleCombo.blockSignals(False)
        self.refreshAngleCurve()
        self.angleComparisonTable.setRowCount(len(summary))
        for row, entry in enumerate(summary.itertuples()):
            cells = (f"{entry.location_zh} · {entry.channel_label}", str(entry.n_start), str(entry.n_end),
                     f"{entry.rms_uv_start:.1f}", f"{entry.rms_uv_end:.1f}",
                     f"{entry.rms_change_percent:+.1f}", f"{entry.peak_angle_start:.0f}",
                     f"{entry.peak_angle_end:.0f}", f"{entry.peak_angle_shift:+.0f}",
                     f"{entry.mdf_change_hz:+.1f}")
            for column, value in enumerate(cells):
                self.angleComparisonTable.setItem(row, column, QTableWidgetItem(value))
        names = list(summary.channel)
        matrix = np.column_stack([profiles[(profiles.channel == name) & (profiles.phase == "all")].mean_percent.to_numpy(float)
                                  for name in names])
        self.angleHeatPlot.clear()
        image = pg.ImageItem(matrix)
        image.setRect(QRectF(0, -.5, 360, len(names)))
        image.setColorMap(pg.colormap.get("CET-L4"))
        image.setLevels((0, 100))
        self.angleHeatPlot.addItem(image)
        self.angleHeatPlot.getAxis("left").setTicks([[(i, f'{summary.iloc[i].location_zh} · {sync["channel_names"][name]}')
                                                      for i, name in enumerate(names)]])
        self.angleHeatPlot.setXRange(0, 360, padding=0)
        self.angleHeatPhaseLine = pg.InfiniteLine(pos=self.anglePhaseSpin.value(), angle=90,pen=pg.mkPen("#555555", width=2, style=Qt.DashLine),)
        self.angleHeatPlot.addItem(self.angleHeatPhaseLine)
        self.refreshAnglePhase()
        self.refreshAngleReport()
        self.angleExportButton.setEnabled(True)

    def refreshAngleReport(self) -> None:
        """Present the reproducible, PPT-style numerical findings in Qt."""
        if self.angleAnalysisResult is None:
            self.clearAngleReportTables()
            return
        result = self.angleAnalysisResult
        summary = result["summary"].copy()
        sync, settings = result["sync"], result["settings"]
        if summary.empty:
            self.clearAngleReportTables()
            return

        ordered = summary.sort_values(["side", "location_zh", "channel_label"])
        top_rms = summary.loc[summary.rms_change_percent.idxmax()]
        lowest_mdf = summary.loc[summary.mdf_change_hz.idxmin()]
        rms_up = int((summary.rms_change_percent > 0).sum())
        mdf_down = int((summary.mdf_change_hz < 0).sum())
        phase_name = sync["angle_label"]
        calibration = "已校正角度" if sync["angle_calibrated"] else "相對踩踏相位"
        lines = [
            "踩踏角度 EMG 完整分析報告",
            "=" * 38,
            "",
            "【測試與同步】",
            f"角度基準：{phase_name}（{calibration}）",
            f"有效踩踏圈：{sync['valid_cycles']} 圈",
            f"前段：{settings['start'][0]:g}–{settings['start'][1]:g} 秒；後段：{settings['end'][0]:g}–{settings['end'][1]:g} 秒",
            f"EMG 時鐘比例：{sync['scale']:.5f}；起點偏移：{sync['offset_s']:+.3f} 秒",
            f"側別來源：{sync.get('side_source', '目前設定')}",
            "",
            "【通道與貼片對應】",
        ]
        for entry in ordered.itertuples():
            lines.append(f"{entry.location_zh}：{entry.channel_label}")

        lines.extend([
            "",
            "【重點結果】",
            f"RMS 上升通道：{rms_up}/{len(summary)}；MDF 下降通道：{mdf_down}/{len(summary)}。",
            f"最大 RMS 變化：{top_rms.location_zh} ({top_rms.channel_label}) "
            f"{top_rms.rms_change_percent:+.1f}% ({top_rms.rms_uv_start:.1f} → {top_rms.rms_uv_end:.1f} µV)。",
            f"最大 MDF 下降：{lowest_mdf.location_zh} ({lowest_mdf.channel_label}) "
            f"{lowest_mdf.mdf_change_hz:+.1f} Hz ({lowest_mdf.mdf_start:.1f} → {lowest_mdf.mdf_end:.1f} Hz)。",
            "",
            "【通道前後段數值】",
            "請參照下方表格。",
        ])

        weak = ordered[ordered.norm_uv < 10]
        lines.extend(["", "【判讀限制】"])
        if not sync["angle_calibrated"]:
            lines.append("目前為相對踩踏相位；若要解釋 TDC 絕對角度，需加入可重現的影片或曲柄同步校正。")
        lines.append("每條肌肉以自身 99 百分位正規化；可比較同一肌肉的時間變化，不可跨肌肉排名出力。")
        lines.append("EMG 振幅不等於肌力、力矩或踩踏效率；必須與踏板功率、動作影片一起解釋。")
        if not weak.empty:
            labels = "、".join(f"{row.location_zh} ({row.channel_label})" for row in weak.itertuples())
            lines.append(f"訊號偏弱、需謹慎解讀：{labels}。")
        self.setAngleReportTableRows(self.angleReportSyncTable, (
            ("角度基準", f"{phase_name}（{calibration}）"),
            ("有效踩踏圈", f"{sync['valid_cycles']} 圈"),
            ("分析區間", f"前段 {settings['start'][0]:g}–{settings['start'][1]:g} 秒；後段 {settings['end'][0]:g}–{settings['end'][1]:g} 秒"),
            ("EMG 時鐘同步", f"比例 {sync['scale']:.5f}；起點偏移 {sync['offset_s']:+.3f} 秒"),
            ("側別來源", sync.get("side_source", "目前設定")),
        ))
        self.setAngleReportTableRows(
            self.angleReportMappingTable,
            tuple((entry.location_zh, entry.channel_label) for entry in ordered.itertuples()),
        )
        self.setAngleReportTableRows(self.angleReportHighlightsTable, (
            ("RMS 上升通道", f"{rms_up}/{len(summary)}"),
            ("MDF 下降通道", f"{mdf_down}/{len(summary)}"),
            ("最大 RMS 變化",
             f"{top_rms.location_zh} ({top_rms.channel_label}) {top_rms.rms_change_percent:+.1f}% "
             f"({top_rms.rms_uv_start:.1f} → {top_rms.rms_uv_end:.1f} µV)"),
            ("最大 MDF 下降",
             f"{lowest_mdf.location_zh} ({lowest_mdf.channel_label}) {lowest_mdf.mdf_change_hz:+.1f} Hz "
             f"({lowest_mdf.mdf_start:.1f} → {lowest_mdf.mdf_end:.1f} Hz)"),
        ))
        limitations = []
        if not sync["angle_calibrated"]:
            limitations.append(("目前為相對踩踏相位；若要解釋 TDC 絕對角度，需加入可重現的影片或曲柄同步校正。",))
        limitations.append(("每條肌肉以自身 99 百分位正規化；可比較同一肌肉的時間變化，不可跨肌肉排名出力。",))
        limitations.append(("EMG 振幅不等於肌力、力矩或踩踏效率；必須與踩板功率、動作影片一起解釋。",))
        if not weak.empty:
            labels = "、".join(f"{row.location_zh} ({row.channel_label})" for row in weak.itertuples())
            limitations.append((f"訊號偏弱、需謹慎解讀：{labels}。",))
        self.setAngleReportTableRows(self.angleReportLimitationsTable, limitations)
        self.refreshAngleReportChannelTable(ordered)
        self.refreshAngleReportCharts(ordered)
        self.refreshAngleReportProfiles()
        self.refreshAngleReportPolarProfiles()

    def clearAngleReportTables(self) -> None:
        for table in (self.angleReportSyncTable, self.angleReportMappingTable,
                      self.angleReportHighlightsTable, self.angleReportChannelTable,
                      self.angleReportLimitationsTable):
            table.clearContents()
            table.setRowCount(0)
        if hasattr(self, "angleReportPolarGrid"):
            self.clearAngleReportPolarProfiles()

    @staticmethod
    def setAngleReportTableRows(table: QTableWidget, rows) -> None:
        table.clearContents()
        table.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(row_index, column, item)
        table.resizeRowsToContents()
        content_height = table.horizontalHeader().height() + sum(
            table.rowHeight(row) for row in range(table.rowCount())
        ) + 6
        table.setMinimumHeight(max(110, content_height))

    def refreshAngleReportChannelTable(self, ordered) -> None:
        """Present each channel's early/late measurements in readable columns."""
        table = self.angleReportChannelTable
        table.clearContents()
        table.setRowCount(len(ordered))
        for row_index, entry in enumerate(ordered.itertuples()):
            rms_up = entry.rms_change_percent > 0
            mdf_down = entry.mdf_change_hz < 0
            if rms_up and mdf_down:
                interpretation = "RMS↑、MDF↓：疲勞相關趨勢"
            elif rms_up:
                interpretation = "RMS↑；MDF未下降"
            elif mdf_down:
                interpretation = "MDF↓；RMS未上升"
            else:
                interpretation = "前後變化不一致"
            values = (
                f"{entry.location_zh} / {entry.channel_label}",
                f"{entry.rms_uv_start:.1f} → {entry.rms_uv_end:.1f}",
                f"{entry.rms_change_percent:+.1f}%",
                f"{entry.mdf_start:.1f} → {entry.mdf_end:.1f}",
                f"{entry.peak_angle_shift:+.0f}°",
                interpretation,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter if column else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(row_index, column, item)
        table.resizeRowsToContents()
        content_height = table.horizontalHeader().height() + sum(
            table.rowHeight(row) for row in range(table.rowCount())
        ) + 6
        table.setMinimumHeight(max(110, content_height))

    def refreshAngleReportCharts(self, ordered) -> None:
        """Draw PPT-style grouped columns: one muscle, left/right side by side."""
        muscle_order = ("RF", "VM", "VL", "BF", "GAS", "SOL", "TA")
        groups = [muscle for muscle in muscle_order if muscle in set(ordered.muscle)]
        groups.extend(muscle for muscle in ordered.muscle.dropna().unique() if muscle not in groups)
        if not groups:
            return
        labels, left_rows, right_rows = [], [], []
        for muscle in groups:
            pair = ordered[ordered.muscle == muscle]
            exemplar = pair.iloc[0]
            muscle_name = exemplar.location_zh[1:] if len(exemplar.location_zh) > 1 else exemplar.location_zh
            # The x axis groups left/right bars by anatomy; retain the
            # conventional EMG abbreviation so GAS/SOL/etc. are explicit.
            labels.append(f"{muscle_name}\n({muscle})")
            left_rows.append(pair[pair.side == "L"].iloc[0] if not pair[pair.side == "L"].empty else None)
            right_rows.append(pair[pair.side == "R"].iloc[0] if not pair[pair.side == "R"].empty else None)
        positions = np.arange(len(groups), dtype=float)
        chart_specs = (
            (self.angleReportRmsPlot, "rms_change_percent", "RMS 變化（%）", "%"),
            (self.angleReportMdfPlot, "mdf_change_hz", "MDF 變化（Hz）", " Hz"),
        )
        for plot, column, axis_label, unit in chart_specs:
            plot.clear()
            left_values = np.array([float(getattr(entry, column)) if entry is not None else np.nan for entry in left_rows])
            right_values = np.array([float(getattr(entry, column)) if entry is not None else np.nan for entry in right_rows])
            plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#6b7280", width=1)))
            plot.addItem(pg.BarGraphItem(x=positions - .19, height=left_values, width=.34,
                                         brush=pg.mkBrush("#1684d7"), pen=pg.mkPen("#1684d7")))
            plot.addItem(pg.BarGraphItem(x=positions + .19, height=right_values, width=.34,
                                         brush=pg.mkBrush("#d97706"), pen=pg.mkPen("#d97706")))
            # Write the signed change directly above/below every bar.  The
            # colours retain the left/right convention used by the chart.
            for x_values, values, color in ((positions - .19, left_values, "#0969ad"),
                                            (positions + .19, right_values, "#a45100")):
                for x, value in zip(x_values, values, strict=True):
                    if not np.isfinite(value):
                        continue
                    label = pg.TextItem(f"{value:+.1f}{unit}", color=color, anchor=(.5, 1.15 if value >= 0 else -.15))
                    label.setFont(QFont("Segoe UI", 8))
                    label.setPos(float(x), float(value))
                    plot.addItem(label)
            plot.setLabel("left", axis_label)
            plot.getAxis("bottom").setTicks([list(zip(positions, labels, strict=True))])
            plot.getAxis("bottom").setHeight(42)
            all_values = np.r_[left_values, right_values]
            lower, upper = float(np.nanmin(all_values)), float(np.nanmax(all_values))
            # Extra space keeps the signed labels inside the plot area.
            padding = max(3.0, (upper - lower) * .22)
            plot.setYRange(min(0, lower - padding), max(0, upper + padding), padding=0)
            plot.setXRange(-.7, len(groups) - .3, padding=0)
            plot.showGrid(x=False, y=True, alpha=.18)

    def refreshAngleReportFatigueTrends(self) -> None:
        """Match PPT slides 26/27 with separate left/right cycle trends."""
        plots = self.angleReportFatigueTrendPlots
        for plot in plots:
            plot.clear()
            if plot.getPlotItem().legend is None:
                plot.addLegend(offset=(8, 8), colCount=2)
            else:
                plot.getPlotItem().legend.clear()
        if self.angleAnalysisResult is None:
            return
        cycles = self.angleAnalysisResult["cycles"]
        if cycles.empty:
            return
        selected_muscle = self.angleReportFatigueMuscleCombo.currentData()
        metric_plots = (("rms_uv", plots[0]), ("mdf_hz", plots[1]))
        for metric, plot in metric_plots:
            metric_zh = "RMS" if metric == "rms_uv" else "MDF"
            for side, side_zh, color in (("L", "左腳", "#1684d7"), ("R", "右腳", "#d97706")):
                subset = cycles[cycles.side == side]
                if selected_muscle:
                    subset = subset[subset.muscle == selected_muscle]
                if subset.empty:
                    continue
                row = subset.sort_values("time_s")
                values = row[metric].to_numpy(float)
                # Same smoothing window as the PPT trends: 9 pedal cycles.
                smoothed = row[metric].rolling(9, min_periods=3, center=True).mean().to_numpy(float)
                x = np.arange(1, len(values) + 1, dtype=float)
                plot.plot(x, smoothed, pen=pg.mkPen(color, width=2), name=side_zh)
            muscle_label = selected_muscle or "全部肌肉"
            plot.setTitle(f"{muscle_label}：逐圈 {metric_zh} 趨勢（藍：左腳；橘：右腳；9 圈移動平均）")

    def refreshAngleReportProfiles(self) -> None:
        """Create PPT-like early/late angle profiles, paired by muscle and side."""
        if self.angleAnalysisResult is None:
            return
        result = self.angleAnalysisResult
        summary, profiles = result["summary"], result["profiles"]
        self.angleReportProfiles.clear()
        muscle_order = ("RF", "VM", "VL", "BF", "GAS", "SOL", "TA")
        available = [muscle for muscle in muscle_order if muscle in set(summary.muscle)]
        available.extend(muscle for muscle in summary.muscle.dropna().unique() if muscle not in available)
        selected_profile = self.angleReportProfileMuscleCombo.currentData()
        self.angleReportProfileMuscleCombo.blockSignals(True)
        self.angleReportProfileMuscleCombo.clear()
        for muscle in available:
            exemplar = summary[summary.muscle == muscle].iloc[0]
            label = exemplar.location_zh[1:] if len(exemplar.location_zh) > 1 else exemplar.location_zh
            self.angleReportProfileMuscleCombo.addItem(f"{label} ({muscle})", muscle)
        if selected_profile is not None:
            index = self.angleReportProfileMuscleCombo.findData(selected_profile)
            if index >= 0:
                self.angleReportProfileMuscleCombo.setCurrentIndex(index)
        self.angleReportProfileMuscleCombo.blockSignals(False)
        selected_profile = self.angleReportProfileMuscleCombo.currentData()
        shown_muscles = [selected_profile] if selected_profile else available[:1]
        for row, muscle in enumerate(shown_muscles):
            for col, side in enumerate(("L", "R")):
                matches = summary[(summary.muscle == muscle) & (summary.side == side)]
                if matches.empty:
                    continue
                entry = matches.iloc[0]
                plot = self.angleReportProfiles.addPlot(row=row, col=col)
                plot.setTitle(
                    f"{entry.location_zh} {entry.channel_label}  |  RMS {entry.rms_change_percent:+.1f}%"
                )
                for phase, color, label in (("start", "#1684d7", "前段"),
                                            ("end", "#d13438", "後段")):
                    curve = profiles[(profiles.channel == entry.channel) & (profiles.phase == phase)]
                    plot.plot(curve.angle_bin_center.to_numpy(float), curve.mean_percent.to_numpy(float),
                              pen=pg.mkPen(color, width=2), name=label if row == 0 and col == 0 else None)
                plot.setXRange(0, 360, padding=0)
                plot.setYRange(0, 105, padding=0)
                plot.setLabel("bottom", "踩踏角度", units="°")
                if col == 0:
                    plot.setLabel("left", "相對活化", units="%")
                plot.showGrid(x=True, y=True, alpha=.16)
                self.lockAnalysisPlots(plot)
        self.angleReportProfiles.setMinimumHeight(420)
        self.applySummaryPlotTheme()
        selected = self.angleReportCycleMuscleCombo.currentData()
        selected_table = self.angleReportPhaseMuscleCombo.currentData()
        selected_fatigue = self.angleReportFatigueMuscleCombo.currentData()
        self.angleReportCycleMuscleCombo.blockSignals(True)
        self.angleReportPhaseMuscleCombo.blockSignals(True)
        self.angleReportFatigueMuscleCombo.blockSignals(True)
        self.angleReportCycleMuscleCombo.clear()
        self.angleReportPhaseMuscleCombo.clear()
        self.angleReportFatigueMuscleCombo.clear()
        for muscle in available:
            exemplar = summary[summary.muscle == muscle].iloc[0]
            label = exemplar.location_zh[1:] if len(exemplar.location_zh) > 1 else exemplar.location_zh
            self.angleReportCycleMuscleCombo.addItem(f"{label} ({muscle})", muscle)
            self.angleReportPhaseMuscleCombo.addItem(f"{label} ({muscle})", muscle)
            self.angleReportFatigueMuscleCombo.addItem(f"{label} ({muscle})", muscle)
        if selected is not None:
            index = self.angleReportCycleMuscleCombo.findData(selected)
            if index >= 0:
                self.angleReportCycleMuscleCombo.setCurrentIndex(index)
        if selected_table is not None:
            index = self.angleReportPhaseMuscleCombo.findData(selected_table)
            if index >= 0:
                self.angleReportPhaseMuscleCombo.setCurrentIndex(index)
        if selected_fatigue is not None:
            index = self.angleReportFatigueMuscleCombo.findData(selected_fatigue)
            if index >= 0:
                self.angleReportFatigueMuscleCombo.setCurrentIndex(index)
        self.angleReportCycleMuscleCombo.blockSignals(False)
        self.angleReportPhaseMuscleCombo.blockSignals(False)
        self.angleReportFatigueMuscleCombo.blockSignals(False)
        self.refreshAngleReportCycleTrends()
        self.refreshAngleReportPhaseTable()
        self.refreshAngleReportFatigueTrends()

    def clearAngleReportPolarProfiles(self) -> None:
        while self.angleReportPolarGrid.count():
            item = self.angleReportPolarGrid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def refreshAngleReportPolarProfiles(self) -> None:
        """Show the export's polar angle view directly in the Qt report."""
        self.clearAngleReportPolarProfiles()
        if self.angleAnalysisResult is None:
            return
        summary = self.angleAnalysisResult["summary"]
        profiles = self.angleAnalysisResult["profiles"]
        if summary.empty:
            return
        muscle_order = ("RF", "VM", "VL", "BF", "GAS", "SOL", "TA")
        available = [muscle for muscle in muscle_order if muscle in set(summary.muscle)]
        available.extend(muscle for muscle in summary.muscle.dropna().unique() if muscle not in available)

        selected = self.angleReportPolarMuscleCombo.currentData()
        self.angleReportPolarMuscleCombo.blockSignals(True)
        self.angleReportPolarMuscleCombo.clear()
        self.angleReportPolarMuscleCombo.addItem("所有肌肉", None)
        for muscle in available:
            exemplar = summary[summary.muscle == muscle].iloc[0]
            label = exemplar.location_zh[1:] if len(exemplar.location_zh) > 1 else exemplar.location_zh
            self.angleReportPolarMuscleCombo.addItem(f"{label} ({muscle})", muscle)
        if selected is not None:
            index = self.angleReportPolarMuscleCombo.findData(selected)
            if index >= 0:
                self.angleReportPolarMuscleCombo.setCurrentIndex(index)
        self.angleReportPolarMuscleCombo.blockSignals(False)

        selected = self.angleReportPolarMuscleCombo.currentData()
        entries = summary[summary.muscle == selected] if selected else summary
        entries = entries.sort_values(["side", "location_zh", "channel_label"])
        for index, entry in enumerate(entries.itertuples()):
            start = profiles[(profiles.channel == entry.channel) & (profiles.phase == "start")]
            end = profiles[(profiles.channel == entry.channel) & (profiles.phase == "end")]
            if start.empty or end.empty:
                continue
            chart = PolarAngleProfileWidget(
                f"{entry.location_zh} · {entry.channel_label}",
                start.angle_bin_center.to_numpy(float), start.mean_percent.to_numpy(float),
                end.angle_bin_center.to_numpy(float), end.mean_percent.to_numpy(float),
            )
            self.angleReportPolarGrid.addWidget(chart, index // 3, index % 3)

    def refreshAngleReportCycleTrends(self) -> None:
        """Match PPT slides 6/8/10/12/14/16/18: eight phase trends per side."""
        for plot in (self.angleReportCycleLeftPlot, self.angleReportCycleRightPlot):
            plot.clear()
            if plot.getPlotItem().legend is None:
                plot.addLegend(offset=(8, 8), colCount=4)
            else:
                plot.getPlotItem().legend.clear()
        if self.angleAnalysisResult is None:
            return
        muscle = self.angleReportCycleMuscleCombo.currentData()
        if not muscle:
            return
        result = self.angleAnalysisResult
        cycles, summary = result["cycles"], result["summary"]
        settings = result["settings"]
        bins = int(settings["bins"])
        bin_centers = (np.arange(bins) + .5) * 360 / bins
        bin_columns = [f"bin_{index}" for index in range(bins)]
        target_angles = tuple(range(0, 360, 45))
        selected_angle = self.angleReportCycleAngleCombo.currentData()
        displayed_angles = target_angles if selected_angle is None else (int(selected_angle),)
        line_colors = ("#1684d7", "#e95f54", "#7e57c2", "#00897b",
                       "#f39c12", "#5c6bc0", "#43a047", "#c2185b")
        for side, plot, side_zh in (("L", self.angleReportCycleLeftPlot, "左腳"),
                                    ("R", self.angleReportCycleRightPlot, "右腳")):
            matches = summary[(summary.muscle == muscle) & (summary.side == side)]
            if matches.empty:
                plot.setTitle(f"{side_zh}：無此肌肉資料")
                continue
            entry = matches.iloc[0]
            rows = cycles[cycles.channel == entry.channel].sort_values("cycle").reset_index(drop=True)
            angle_title = "逐圈 8 角度活化" if selected_angle is None else f"{int(selected_angle)}°逐圈活化"
            plot.setTitle(f"{entry.location_zh} {entry.channel_label} — {angle_title}（5 圈移動平均）")
            x = np.arange(1, len(rows) + 1, dtype=float)
            start_count = int((rows.phase == "start").sum())
            end_indices = np.flatnonzero(rows.phase.to_numpy() == "end")
            if start_count:
                start_region = pg.LinearRegionItem((1, start_count), orientation="vertical", movable=False,
                                                   brush=pg.mkBrush(22, 132, 215, 24), pen=None)
                start_region.setZValue(-10)
                plot.addItem(start_region)
            if len(end_indices):
                end_region = pg.LinearRegionItem((int(end_indices[0]) + 1, len(rows)), orientation="vertical", movable=False,
                                                 brush=pg.mkBrush(209, 52, 56, 24), pen=None)
                end_region.setZValue(-10)
                plot.addItem(end_region)
            for angle, color in zip(target_angles, line_colors, strict=True):
                if angle not in displayed_angles:
                    continue
                distance = np.abs((bin_centers - angle + 180) % 360 - 180)
                columns = [column for column, keep in zip(bin_columns, distance <= 15 + 1e-9, strict=True) if keep]
                values = rows[columns].mean(axis=1).to_numpy(float)
                weights = np.convolve(np.ones(len(values)), np.ones(5), mode="same")
                smoothed = np.convolve(values, np.ones(5), mode="same") / weights
                plot.plot(x, smoothed, pen=pg.mkPen(color, width=2), name=f"{angle}°")
            plot.setXRange(1, max(2, len(rows)), padding=.02)
            plot.setYRange(0, 105, padding=0)
            plot.showGrid(x=True, y=True, alpha=.16)
            self.lockAnalysisPlots(plot)

    def refreshAngleReportPhaseTable(self) -> None:
        """Match PPT slides 7/9/11/13/15/17/19 with an eight-angle table."""
        table = self.angleReportPhaseTable
        table.clearContents()
        if self.angleAnalysisResult is None:
            table.setRowCount(0)
            return
        muscle = self.angleReportPhaseMuscleCombo.currentData()
        if not muscle:
            table.setRowCount(0)
            return
        result = self.angleAnalysisResult
        summary, profiles = result["summary"], result["profiles"]
        bins = int(result["settings"]["bins"])
        centers = (np.arange(bins) + .5) * 360 / bins
        target_angles = tuple(range(0, 360, 45))
        by_side = {
            side: summary[(summary.muscle == muscle) & (summary.side == side)].iloc[0]
            if not summary[(summary.muscle == muscle) & (summary.side == side)].empty else None
            for side in ("L", "R")
        }

        def phase_value(entry, phase: str, angle: int) -> float | None:
            if entry is None:
                return None
            curve = profiles[(profiles.channel == entry.channel) & (profiles.phase == phase)]
            if curve.empty:
                return None
            distance = np.abs((curve.angle_bin_center.to_numpy(float) - angle + 180) % 360 - 180)
            values = curve.mean_percent.to_numpy(float)[distance <= 15 + 1e-9]
            return float(np.mean(values)) if len(values) else None

        table.setRowCount(len(target_angles) + 2)
        for row, angle in enumerate(target_angles):
            left_start = phase_value(by_side["L"], "start", angle)
            left_end = phase_value(by_side["L"], "end", angle)
            right_start = phase_value(by_side["R"], "start", angle)
            right_end = phase_value(by_side["R"], "end", angle)
            values = (
                f"{angle}° (±15°)",
                f"{left_start:.1f}%" if left_start is not None else "—",
                f"{left_end:.1f}%" if left_end is not None else "—",
                f"{left_end - left_start:+.1f}%" if left_start is not None and left_end is not None else "—",
                f"{right_start:.1f}%" if right_start is not None else "—",
                f"{right_end:.1f}%" if right_end is not None else "—",
                f"{right_end - right_start:+.1f}%" if right_start is not None and right_end is not None else "—",
            )
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))

        for row, label, start_key, end_key, unit in (
            (len(target_angles), "RMS", "rms_uv_start", "rms_uv_end", " µV"),
            (len(target_angles) + 1, "MDF", "mdf_start", "mdf_end", " Hz"),
        ):
            values = [label]
            for side in ("L", "R"):
                entry = by_side[side]
                if entry is None:
                    values.extend(("—", "—", "—"))
                    continue
                start, end = float(getattr(entry, start_key)), float(getattr(entry, end_key))
                values.extend((f"{start:.1f}{unit}", f"{end:.1f}{unit}", f"{end - start:+.1f}{unit}"))
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))

    def refreshAnglePhase(self) -> None:
        """Show the direct, phase-specific answer before the detailed plots."""
        if self.angleAnalysisResult is None:
            return
        angle = self.anglePhaseSpin.value()
        values = phase_intensities(self.angleAnalysisResult, angle)
        if values.empty:
            return
        strongest_end = values.iloc[0]
        strongest_start = values.sort_values("start_percent", ascending=False).iloc[0]
        angle_label = self.angleAnalysisResult["sync"]["angle_label"]
        self.anglePhaseLabel.setText(
            f"{angle_label} {angle}°｜後段相對活化最高：{strongest_end.location_zh}"
            f"（{strongest_end.channel_label}）{strongest_end.end_percent:.0f}%；"
            f"前段相對活化最高：{strongest_start.location_zh}（{strongest_start.channel_label}）"
            f"{strongest_start.start_percent:.0f}%。藍色為前段、紅色為後段。"
            "此為各肌肉內的相對 EMG 活化，不代表哪條肌肉實際最費力。"
        )
        self.anglePhasePlot.clear()
        self.anglePhasePlot.setTitle(f"{angle}° 肌肉相對 EMG 活化｜藍色：前段；紅色：後段")
        axis = self.anglePhasePlot.getAxis("left")
        ticks = []
        tokens = (FluentThemeManager.DARK if QApplication.instance().styleHints().colorScheme().name == "Dark"
                  else FluentThemeManager.LIGHT)
        for row, entry in values.iterrows():
            label = f"{entry.location_zh} · {entry.channel_label}"
            ticks.append((row, label))
            self.anglePhasePlot.plot([0, entry.start_percent], [row - .18, row - .18],pen=pg.mkPen(tokens["brand_background"], width=8))
            self.anglePhasePlot.plot([0, entry.end_percent], [row + .18, row + .18],pen=pg.mkPen(tokens["danger"], width=8))
        axis.setTicks([ticks])
        self.anglePhasePlot.setYRange(-.7, len(values) - .3, padding=0)
        self.anglePhasePlot.setXRange(0, max(100, float(values[["start_percent", "end_percent"]].max().max()) * 1.08), padding=0)
        self.anglePhasePlot.showGrid(x=True, y=False, alpha=.18)
        if hasattr(self, "angleHeatPhaseLine"):
            self.angleHeatPhaseLine.setPos(angle)
        self.refreshAngleCurve()

    def refreshAngleCurve(self) -> None:
        self.angleCurvePlot.clear()
        if self.angleAnalysisResult is None:
            return
        name = self.angleMuscleCombo.currentData()
        if not name:
            return
        profiles = self.angleAnalysisResult["profiles"]
        summary = self.angleAnalysisResult["summary"]
        entry = summary[summary.channel == name].iloc[0]
        self.angleCurvePlot.setTitle(
            f"{entry.location_zh}｜RMS {entry.rms_change_percent:+.1f}%｜"
            f"峰值相位 {entry.peak_angle_start:.0f}° → {entry.peak_angle_end:.0f}°（{entry.peak_angle_shift:+.0f}°）")
        self.angleDetailLabel.setText(
            f"{entry.location_zh}｜前段 {entry.n_start} 圈、後段 {entry.n_end} 圈。"
            f"RMS：{entry.rms_uv_start:.1f} → {entry.rms_uv_end:.1f} µV（{entry.rms_change_percent:+.1f}%）；"
            f"峰值：{entry.peak_angle_start:.0f}° → {entry.peak_angle_end:.0f}°（{entry.peak_angle_shift:+.0f}°）。")
        for phase, color, peak in (("start", "#1684d7", entry.peak_angle_start),
                                   ("end", "#d13438", entry.peak_angle_end)):
            sub = profiles[(profiles.channel == name) & (profiles.phase == phase)]
            self.angleCurvePlot.plot(sub.angle_bin_center.to_numpy(float), sub.mean_percent.to_numpy(float),
                                     pen=pg.mkPen(color, width=2),
                                     name=f'{"前段" if phase == "start" else "後段"} {entry.n_start if phase == "start" else entry.n_end} 圈，峰值 {peak:.0f}°')
            self.angleCurvePlot.addItem(pg.InfiniteLine(pos=peak, angle=90, pen=pg.mkPen(color, style=Qt.DashLine)))
        selected_angle = self.anglePhaseSpin.value()
        self.angleCurvePlot.addItem(pg.InfiniteLine(pos=selected_angle, angle=90, pen=pg.mkPen("#555555", width=2, style=Qt.DotLine),label=f"查看 {selected_angle}°", labelOpts={"position": .9, "color": "#555555"},))
        self.angleCurvePlot.setXRange(0, 360, padding=0)

    def showSelectedAngleMuscle(self) -> None:
        row = self.angleComparisonTable.currentRow()
        if row < 0 or self.angleAnalysisResult is None:
            return
        summary = self.angleAnalysisResult["summary"]
        if row >= len(summary):
            return
        channel = summary.iloc[row].channel
        index = self.angleMuscleCombo.findData(channel)
        if index >= 0:
            self.angleMuscleCombo.setCurrentIndex(index)
            self.angleViews.setCurrentWidget(self.angleDetailPage)

    def angleAnalysisFailed(self, message: str) -> None:
        worker = self.angleAnalysisWorker
        if worker is None or worker.emg_path != self.angleEmgPath or worker.pedal_path != self.anglePedalPath:
            return
        self.angleStatusLabel.setText(f"分析失敗：{message}")
        self.angleOverviewLabel.setText(f"本次相位聯合分析未完成：{message}")

    def angleAnalysisFinished(self) -> None:
        self.angleAnalysisWorker = None
        if self.pendingAutoAngleAnalysis:
            QTimer.singleShot(0, self.startAutomaticAngleAnalysis)

    def exportAngleAnalysis(self) -> None:
        if self.angleAnalysisResult is None or self.angleExportWorker is not None:
            return
        self.tabs.setCurrentWidget(self.summaryTab)
        self.summaryTabs.setCurrentIndex(2)
        folder = QFileDialog.getExistingDirectory(self, "選擇角度分析匯出資料夾", self.pathEdit.text().strip())
        if not folder:
            return
        base = Path(folder) / f"angle_analysis_{datetime.now():%Y%m%d_%H%M%S}"
        target = base
        suffix = 2
        while target.exists():
            target = Path(f"{base}_{suffix:02d}")
            suffix += 1
        self.angleExportButton.setEnabled(False)
        self.angleStatusLabel.setText("正在背景匯出同步 CSV、分析表與圖片…")
        worker = AngleExportWorker(self.angleAnalysisResult, target, True)
        self.angleExportWorker = worker
        worker.completed.connect(lambda path: self.angleStatusLabel.setText(f"角度分析已匯出至 {path}"))
        worker.failed.connect(lambda message: self.angleStatusLabel.setText(f"匯出失敗：{message}"))
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(self.angleExportFinished)
        worker.start()

    def angleExportFinished(self) -> None:
        self.angleExportWorker = None
        self.angleExportButton.setEnabled(self.angleAnalysisResult is not None)

    def exportRideReport(self) -> None:
        session = self.rideSession or self.latestRideSession
        if session is None:
            QMessageBox.information(
                self, "匯出 HTML 報表",
                "請先完成或載入一次測試資料。",
            )
            return
        stem = (self.collectionOutput or Path(self.pathEdit.text()) / "cycling").with_suffix("")
        path, _ = QFileDialog.getSaveFileName(
            self, "匯出 HTML 報表", str(stem) + "_report.html", "HTML 網頁 (*.html)"
        )
        if not path:
            return
        try:
            output = export_report(
                Path(path).with_suffix(".html"), session,
                pedal_records=self.summaryRecords,
                ftp_w=self.analysisFtpSpin.value(),
                angle_result=self.angleAnalysisResult,
                reference_session=self.referenceRideSession,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "報表匯出失敗", str(exc))
            return
        self.appendLog(f"HTML 報表已匯出：{output.name}")

    def setSummaryRecords(self, records: list[dict], source: str) -> None:
        """Render one standardized summary on the persistent summary page."""
        self.summaryRecords = list(records)
        self.pedalSummarySource = "imported" if "匯入踏板 CSV" in source else "current"
        if self.angleEmgPath is not None or self.anglePedalPath is not None:
            self.updateAngleFileStatus()
        else:
            self.summarySourceLabel.setText(source)
        self.refreshSummaryAnalysis()

    def refreshSummaryAnalysis(self) -> None:
        """Refresh the numerical report and time-series plots for the selected source."""
        if not self.summaryRecords:
            self.summaryDetails.setText("完成踏板收集，或匯入踏板 CSV 後，摘要會顯示在這裡")
            for label in self.pedalMetricCards.values():
                label.setText("--")
            if self.pedalZoneTable is not None:
                self.pedalZoneTable.clearContents()
            for plot in (self.powerAnalysisPlot, self.cadenceAnalysisPlot, self.balanceAnalysisPlot):
                plot.clear()
            self.leftPowerBalanceRing.setValues(None, None)
            self.rightPowerBalanceRing.setValues(None, None)
            return
        ftp = self.analysisFtpSpin.value()
        self.settings.setValue("analysis/ftp_w", ftp)
        summary = summarize_pedal_records(self.summaryRecords)
        analysis = analyze_pedal_records(self.summaryRecords, ftp)
        self.leftPowerBalanceRing.setValues(
            summary.get("average_left_balance_percent"), summary.get("average_left_power_w"),
        )
        self.rightPowerBalanceRing.setValues(
            summary.get("average_right_balance_percent"), summary.get("average_right_power_w"),
        )
        self.summaryDetails.setText("\n".join([
            *pedal_summary_lines(summary), "", *pedal_analysis_lines(self.summaryRecords, ftp),
        ]))
        for key, label in self.pedalMetricCards.items():
            value = analysis[key]
            label.setText("--" if value is None else f"{value:.0f}" if key in ("peak_5s_w", "coverage_percent") else f"{value:.2f}" if key == "intensity_factor" else f"{value:.0f}")
        if self.pedalZoneTable is not None:
            self.pedalZoneTable.setRowCount(len(analysis["zones"]))
            for row, zone in enumerate(analysis["zones"]):
                for column, value in enumerate((zone["name"], zone["bounds"], f"{zone['seconds']} 秒", f"{zone['percent']:.1f}%")):
                    self.pedalZoneTable.setItem(row, column, QTableWidgetItem(value))
        series = analysis["series"]
        x = np.array([point["elapsed_s"] for point in series], dtype=float)
        power = np.array([np.nan if point["power_w"] is None else point["power_w"] for point in series], dtype=float)
        cadence = np.array([np.nan if point["cadence_rpm"] is None else point["cadence_rpm"] for point in series], dtype=float)
        left = np.array([np.nan if point["left_balance_percent"] is None else point["left_balance_percent"] for point in series], dtype=float)
        for plot in (self.powerAnalysisPlot, self.cadenceAnalysisPlot, self.balanceAnalysisPlot):
            plot.clear()
        if not len(x):
            return
        tokens = FluentThemeManager.DARK if QApplication.instance().styleHints().colorScheme().name == "Dark" else FluentThemeManager.LIGHT
        power_color = QColor(tokens["danger"])
        power_fill = QColor(power_color)
        power_fill.setAlpha(64)
        self.powerAnalysisPlot.plot(
            x, power, pen=pg.mkPen(power_color, width=2), fillLevel=0,
            brush=pg.mkBrush(power_fill), connect="finite",
        )
        average_power = summary.get("average_power_w")
        if average_power is not None:
            self.powerAnalysisPlot.addItem(pg.InfiniteLine(pos=float(average_power), angle=0,
                                                           pen=pg.mkPen(tokens["text_secondary"], style=Qt.DashLine)))
        maximum_power = summary.get("maximum_power_w")
        if maximum_power is not None:
            self.powerAnalysisPlot.addItem(pg.InfiniteLine(pos=float(maximum_power), angle=0,
                                                           pen=pg.mkPen(tokens["danger"], style=Qt.DotLine)))
        if average_power is not None and maximum_power is not None:
            self.powerAnalysisPlot.setTitle(
                f"功率 Power ｜ 平均 {average_power:.0f} W ｜ 最大 {maximum_power:.0f} W"
            )
        else:
            self.powerAnalysisPlot.setTitle("功率 Power ｜ 無足夠的功率資料")
        cadence_color = QColor(tokens["warning"])
        cadence_fill = QColor(cadence_color)
        cadence_fill.setAlpha(64)
        self.cadenceAnalysisPlot.plot(
            x, cadence, pen=pg.mkPen(cadence_color, width=2), fillLevel=0,
            brush=pg.mkBrush(cadence_fill), connect="finite",
        )
        average_cadence = summary.get("average_cadence_rpm")
        if average_cadence is not None:
            self.cadenceAnalysisPlot.addItem(pg.InfiniteLine(pos=float(average_cadence), angle=0,
                                                             pen=pg.mkPen(tokens["text_secondary"], style=Qt.DashLine)))
        maximum_cadence = summary.get("maximum_cadence_rpm")
        if maximum_cadence is not None:
            self.cadenceAnalysisPlot.addItem(pg.InfiniteLine(pos=float(maximum_cadence), angle=0,
                                                             pen=pg.mkPen(tokens["danger"], style=Qt.DotLine)))
        if average_cadence is not None and maximum_cadence is not None:
            self.cadenceAnalysisPlot.setTitle(
                f"踏頻 Cadence ｜ 平均 {average_cadence:.0f} rpm ｜ 最大 {maximum_cadence:.0f} rpm"
            )
        else:
            self.cadenceAnalysisPlot.setTitle("踏頻 Cadence ｜ 無足夠的踏頻資料")
        valid = np.isfinite(left)
        if valid.any():
            self.balanceAnalysisPlot.plot(x[valid], left[valid], pen=None, symbol="o", symbolSize=6,
                                          symbolBrush="#43a047", name="左")
            self.balanceAnalysisPlot.plot(x[valid], 100 - left[valid], pen=None, symbol="o", symbolSize=6,
                                          symbolBrush="#1684d7", name="右")

    def showCurrentSessionSummary(self) -> None:
        if self.rideSession is not None and self.pedalRecorder is not None:
            self.setSummaryRecords(self.pedalRecorder.records, "資料來源：本次騎乘踏板即時資料")
            self.summaryTabs.setCurrentIndex(1)
            return
        if self.collectedRideSession is not None:
            if self.latestPedalRecords:
                self.summaryRecords = list(self.latestPedalRecords)
                self.pedalSummarySource = "current"
                self.refreshSummaryAnalysis()
            self.latestRideSession = self.collectedRideSession
            self.updateAngleFileStatus()
            self.refreshRideAnalysis()
            self.refreshComparison()
            self.summaryTabs.setCurrentIndex(0)
            return
        if not self.latestPedalRecords:
            QMessageBox.information(self, "本次摘要", "本次尚未收集到騎乘資料。")
            return
        self.currentSessionSummaryButton.setEnabled(True)
        self.setSummaryRecords(self.latestPedalRecords, "資料來源：本程式最新收集的踏板資料")

    def importPedalCsvSummary(self) -> None:
        start_dir = str(self.angleEmgPath.parent) if self.angleEmgPath else self.pathEdit.text().strip()
        path, _ = QFileDialog.getOpenFileName(self, "匯入踏板或校正角度 CSV", start_dir, "CSV (*.csv)")
        if not path:
            return
        selected = Path(path)
        try:
            calibrated = is_calibrated_angle_csv(selected)
            if calibrated:
                _angles(selected)
                records = None
            else:
                records = load_pedal_csv(selected)
        except (OSError, UnicodeError, ValueError, csv.Error) as exc:
            QMessageBox.warning(self, "無法匯入踏板 CSV", str(exc))
            return
        self.anglePedalPath = selected
        self.angleAnalysisResult = None
        self.angleExportButton.setEnabled(False)
        self.updateAngleFileStatus()
        if calibrated:
            self.summaryRecords = []
            self.pedalSummarySource = "imported"
            self.refreshSummaryAnalysis()
            self.summaryDetails.setText("已匯入校正角度 CSV；此檔沒有功率摘要。")
            self.updateAngleFileStatus()
            self.summaryTabs.setCurrentIndex(2)
            self.appendLog(f"已匯入校正角度 CSV：{selected.name}")
        else:
            self.setSummaryRecords(records, f"資料來源：匯入踏板 CSV — {selected.name}")
            self.summaryTabs.setCurrentIndex(1)
            self.appendLog(f"已匯入踏板 CSV：{selected.name}（{len(records)} 筆資料）")
        self.queueAngleAnalysis()
