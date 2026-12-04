from __future__ import annotations
import math
from pipeline.uploader import UploadError
from pipeline.uploader import fetch_baseline_rows as fetchBaselineRows
from pipeline.uploader import fetch_baseline_sessions as fetchBaselineSessions

from .components import (
    BaselineSettingsDialog,
    CHANNEL_COUNT,
    CalibrationSession,
    CollectionInfoRecorder,
    EMGAnalysisImportWorker,
    EMGPreprocessor,
    FilterSettings,
    FluentThemeManager,
    MAPPING_PATH,
    MappingEditorDialog,
    Path,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    RMSFeatureExtractor,
    SensorMapping,
    StreamWorker,
    add_point,
    asdict,
    compare_rms,
    datetime,
    duplicateMappingSlots,
    infoOutputPath,
    load_raw_emg_csv,
    matchesCsvColumn,
    np,
    pedalOutputPath,
    prefixed_id,
    saveMappings,
    trainerOutputPath,
)


class EmgMixin:

    def editMappings(self) -> None:
        active_slots = {index + 1 for index, active in enumerate(self.sensorActive) if active}
        dialog = MappingEditorDialog(self.mappings, active_slots, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mappings = dialog.mappings()
            saveMappings(MAPPING_PATH, self.mappings)
            self.updateSensorRows()
            self.syncMuscleMap()
            self.rebuildPlots()

    def saveInlineMappings(self) -> None:
        """Persist mappings edited directly in the EMG connection panel."""
        mappings = [
            SensorMapping(slot, chinese.text().strip(), english.text().strip(), abbreviation.text().strip())
            for slot, (chinese, english, abbreviation) in enumerate(self.inlineMappingEdits, 1)
        ]
        duplicates = duplicateMappingSlots(mappings)
        if duplicates:
            conflicts = "\n".join(
                f"{muscle.title()} ({side.upper() or '?'}): " + ", ".join(f"S{slot:02d}" for slot in slots)
                for (muscle, side), slots in duplicates.items()
            )
            QMessageBox.warning(
                self,
                "感測器對應",
                "發現重複的肌肉與側別對應：\n" + conflicts,
            )
            return
        self.mappings = mappings
        saveMappings(MAPPING_PATH, self.mappings)
        self.updateSensorRows()
        self.syncMuscleMap()
        self.rebuildPlots()
        self.appendLog("已儲存 EMG 感測器對應")

    def updateSensorRows(self) -> None:
        for index, mapping in enumerate(self.mappings):
            side = mapping.abbreviation.rsplit("-", 1)[-1] if "-" in mapping.abbreviation else ""
            title = f"{side} {mapping.english_name.upper()}" if side in {"R", "L"} else mapping.english_name.upper()
            detected = self.sensorActive[index]
            if hasattr(self, "inlineSensorStateLabels"):
                state_label = self.inlineSensorStateLabels[index]
                state_label.setText("已啟用" if detected else "未啟用" if self.sensorStatesKnown else "待測試")
                FluentThemeManager.set_property(state_label, "fluentSeverity", "success" if detected else "info")
            self.sensorChecks[index].setLabels(f"S{mapping.slot:02d} · {mapping.chinese_name}", mapping.english_name)
            serial = self.sensorSerials.get(mapping.slot, "未取得 SID")
            tooltip = f"S{mapping.slot:02d} · {title}\nSID：{serial}"
            self.sensorRows[index].setToolTip(tooltip)
            self.sensorIcons[index].setToolTip(tooltip)
            self.sensorChecks[index].setToolTip(tooltip)
            self.sensorRows[index].setVisible(True)
            self.updateBaselineRow(index)
        if hasattr(self, "activeSlotsLabel"):
            active_text = ", ".join(f"S{index + 1:02d}" for index, active in enumerate(self.sensorActive) if active)
            self.activeSlotsLabel.setText(f"目前啟用感測器：{active_text or '無'}")
        self.syncMuscleMap()

    def mappingIdentity(self, channel: int) -> str:
        mapping = self.mappings[channel]
        return f"{mapping.english_name.strip()}|{mapping.abbreviation.strip()}"

    def updateBaselineRow(self, channel: int, current_mv: float | None = None) -> None:
        slot = channel + 1
        result = self.baselineManager.evaluate(slot, current_mv, self.mappingIdentity(channel), self.sensorSerials.get(slot, "Unknown SID"), self.currentSampleRate, self.filterSettings)
        status_changed = self.muscleStatuses.get(slot) != result["state"]
        self.muscleStatuses[slot] = result["state"]
        current = "--" if result["current_mv"] is None else f"{result['current_mv']:.3f} mV"
        baseline = "--" if result["baseline_mv"] is None else f"{result['baseline_mv']:.3f} mV"
        delta = "--" if result["delta_mv"] is None else f"{result['delta_mv']:+.3f} mV"
        percent = "--" if result["percent"] is None else f"{result['percent']:+.1f}%"
        ratio = "--" if result["percent"] is None else f"{1 + result['percent'] / 100:.2f} 倍"
        if channel < len(self.baselineMetricLabels):
            comparison = f"差異：{delta}｜變化：{percent}"
            self.baselineMetricLabels[channel].setText(f"目前 RMS：{current}\n基準：{baseline}｜{comparison}")
            self.baselineStatusLabels[channel].setText(result["text"])
            self.baselineStatusLabels[channel].setToolTip("狀態是相對基準偏離程度，並非醫療診斷。")
        FluentThemeManager.set_property(self.sensorRows[channel], "emgStatus", result["state"])
        if status_changed:
            self.syncMuscleMap()

    def startBaselineCalibration(self) -> None:
        if self.databasePendingSave is not None:
            QMessageBox.information(self, "基準測量", "請先儲存或捨棄上一筆測試。")
            return
        if self.databaseWriter is not None and self.databaseWriter.isRunning():
            QMessageBox.information(self, "基準測量", "請等待上一筆測試儲存完成。")
            return
        if self.streamWorker and self.streamWorker.isRunning():
            QMessageBox.information(self, "基準測量", "請先停止目前的串流，再開始基準測量。")
            return
        if not self.useEmgCheck.isChecked() or not any(self.sensorActive):
            QMessageBox.warning(self, "基準測量", "請先連線測試，確認至少一個 EMG 感測器啟用。")
            return
        if not self.collectionSetupIsValid():
            return
        protocol, accepted = QInputDialog.getText(self, "基準測量說明", "動作/姿勢/阻力/踏頻（待臨床確認）：", text=self.baselineManager.protocol)
        if not accepted:
            return
        self.baselineManager.protocol = protocol.strip()
        self.previousBaselineRecords = dict(self.baselineManager.records)
        self.pendingBaselineRecords = None
        self.decisionBeforeCalibration = self.currentTestDecision
        self.currentTestDecision = None
        self.calibrationOnly = True
        self.calibrationSession = None
        self.startStream()

    def importBaselineCsv(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "匯入原始 EMG 基準 CSV", self.pathEdit.text().strip(), "CSV files (*.csv)")
        if not filename:
            return
        path = Path(filename)
        try:
            _, columns, sample_rate = load_raw_emg_csv(path)
            channel_columns: list[tuple[int, str]] = []
            for index, mapping in enumerate(self.mappings):
                header = next((name for name in columns if matchesCsvColumn(mapping, name)), None)
                if header is not None:
                    channel_columns.append((index, header))
            if not channel_columns:
                raise ValueError("CSV 欄位沒有符合目前肌肉對應的 EMG 名稱。")
            frames = np.column_stack([columns[header] for _, header in channel_columns])
            filtered = EMGPreprocessor(len(channel_columns), sample_rate, self.filterSettings).process(frames)
            session = CalibrationSession(sample_rate, set(range(len(channel_columns))))
            session.add(filtered)
            if not session.complete:
                raise ValueError("CSV 的前 20 秒資料不足。")
            imported, invalid = [], []
            for compact_channel, (channel, _header) in enumerate(channel_columns):
                rms_mv = session.rms_mv(compact_channel)
                if rms_mv is None or rms_mv <= 1e-9:
                    invalid.append(f"S{channel + 1:02d}")
                    continue
                self.baselineManager.set_imported(channel + 1, rms_mv, self.mappingIdentity(channel), sample_rate, self.filterSettings, path.name)
                imported.append(f"S{channel + 1:02d}")
            if not imported:
                raise ValueError("CSV 沒有可建立的有效基準。")
            self.baselineManager.save()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "匯入基準 CSV 失敗", str(exc))
            return
        self.currentSampleRate = sample_rate
        self.calibrationLabel.setText(f"已匯入 {path.name}：{', '.join(imported)}" + (f"；無效：{', '.join(invalid)}" if invalid else ""))
        self.updateSensorRows()
        self.showBaselineSettings()

    def baselineSlotForMuscle(self, muscle_name: str) -> int | None:
        """伺服器的 muscle_name → 本機 slot。

        跨端唯一慣例是 ``"{english_name}|{abbreviation}"``（= ``mappingIdentity()``
        = 網站 ``importers`` 的 ``mapping_name``）。為相容舊資料，也接受
        「中文名 (縮寫)」與單純的縮寫。基準屬於「肌肉」而非線路，所以一律以本機
        對照表的 slot 為準。
        """
        name = str(muscle_name or "").strip().casefold()
        if not name:
            return None
        for mapping in self.mappings:
            abbreviation = mapping.abbreviation.strip()
            candidates = {
                self.mappingIdentity(mapping.slot - 1).casefold(),
                f"{mapping.chinese_name.strip()} ({abbreviation})".casefold(),
                mapping.chinese_name.strip().casefold(),
            }
            if abbreviation:
                candidates.add(abbreviation.casefold())
            if name in {item for item in candidates if item}:
                return mapping.slot
        return None

    def importBaselineFromDatabase(self) -> None:
        """從伺服器取得既有基準（Model B：走裝置 API，收集端不直連資料庫）。

        /api/v1/baselines 取清單 → 使用者挑一筆 → /api/v1/baselines/<test_id>
        取逐肌肉基準值。伺服器若沒附量測設定（取樣率／濾波／SID），就要使用者
        人工確認後才套用，並記成 ``database_manual``，避免拿不同條件的值做比較。
        """
        config = self.activeDatabaseConfig
        if config is None:
            QMessageBox.warning(self, "從伺服器取得基準", "請先在設定頁測試伺服器連線。")
            return
        patient_id = self.subjectInfo().patientId
        if not patient_id:
            QMessageBox.warning(self, "從伺服器取得基準", "請先選擇受測者。")
            return
        try:
            sessions = fetchBaselineSessions(config, str(patient_id))
            if not sessions:
                QMessageBox.information(self, "從伺服器取得基準",
                                        "此受測者在伺服器上還沒有可用的基準值。")
                return
            labels = [f"{item.get('created_at', '')}｜{item.get('action_type') or '未記錄動作'}"
                      f"｜{item.get('muscle_count', 0)} 個肌肉｜{item.get('test_id', '')}"
                      for item in sessions]
            choice, accepted = QInputDialog.getItem(
                self, "從伺服器選擇基準", "選擇基準測試：", labels, 0, False)
            if not accepted:
                return
            selected = sessions[labels.index(choice)]
            detail = fetchBaselineRows(config, str(selected.get("test_id") or ""))
        except UploadError as exc:
            QMessageBox.warning(self, "讀取伺服器基準失敗", str(exc))
            return

        rows = list(detail.get("rows") or [])
        metadata = detail.get("metadata") or selected.get("metadata")
        legacy = not metadata
        if legacy:
            answer = QMessageBox.warning(
                self, "伺服器基準缺少量測設定",
                "這筆紀錄沒有取樣率、濾波設定或感測器 SID。\n"
                "若確認它與目前量測條件相同，可將其作為人工確認的基準套用。",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Ok:
                return
            rate, filters, sids = self.currentSampleRate, asdict(self.filterSettings), {}
        else:
            try:
                rate = float(metadata["sample_rate_hz"])
                filters = dict(metadata["filter"])
                sids = dict(metadata.get("sids") or {})
                if not math.isfinite(rate) or rate <= 0:
                    raise ValueError("無效取樣率")
                FilterSettings(**filters).validate(rate)
            except (KeyError, TypeError, ValueError) as exc:
                QMessageBox.warning(self, "基準量測設定無效", str(exc))
                return

        matched, skipped = [], []
        for row in rows:
            name = str(row.get("muscle_name") or "")
            slot = self.baselineSlotForMuscle(name)
            value = row.get("rms_mv")
            value = float(value) if isinstance(value, (int, float)) else None
            if (slot is None or value is None or value <= 1e-9
                    or str(row.get("quality") or "").upper() not in {"VALID", ""}):
                skipped.append(name or "未命名")
                continue
            serial = str(row.get("sensor_serial") or sids.get(str(slot)) or "")
            if not legacy and not serial:
                skipped.append(name)
                continue
            matched.append((slot, value, serial, str(row.get("protocol") or "")))
        if not matched:
            QMessageBox.warning(self, "無法套用基準",
                                "沒有符合目前肌肉對應且有效的伺服器基準。")
            return

        summary = "、".join(f"S{slot:02d}" for slot, *_ in matched)
        warning = f"將套用 {len(matched)} 個肌肉基準：{summary}。"
        if skipped:
            warning += f"\n另有 {len(skipped)} 筆未套用（名稱、品質或量測資訊不符）。"
        if not legacy:
            warning += "\n原量測設定會保留；與目前設定不同時仍會計算偏離，但會標記為「基準不相容」供臨床判讀。"
        if QMessageBox.question(self, "確認套用伺服器基準", warning) != QMessageBox.StandardButton.Yes:
            return

        test_id = str(selected.get("test_id") or "")
        recorded_at = str(detail.get("created_at") or selected.get("created_at") or "")
        previous = dict(self.baselineManager.records)
        try:
            for slot, value, serial, protocol in matched:
                self.baselineManager.set_database(
                    slot, value, self.mappingIdentity(slot - 1),
                    serial or self.sensorSerials.get(slot, "Manual mapping edit"),
                    rate, filters, test_id, recorded_at, protocol,
                    manually_confirmed=legacy,
                )
            self.baselineManager.save()
        except (OSError, ValueError) as exc:
            self.baselineManager.records = previous
            QMessageBox.warning(self, "套用伺服器基準失敗", str(exc))
            return
        self.calibrationLabel.setText(f"已套用伺服器基準（{len(matched)} 個肌肉）")
        self.updateSensorRows()

    def editManualBaseline(self) -> None:
        choices = [f"S{index + 1:02d} {mapping.abbreviation or mapping.english_name}" for index, mapping in enumerate(self.mappings)]
        choice, accepted = QInputDialog.getItem(self, "手動修改基準", "肌肉/通道：", choices, 0, False)
        if not accepted:
            return
        channel = choices.index(choice)
        previous = self.baselineManager.records.get(channel + 1)
        value, accepted = QInputDialog.getDouble(self, "手動修改基準", "RMS (mV)：", previous.rms_mv if previous else 0.1, 0.000001, 10000, 6)
        if not accepted:
            return
        reason, accepted = QInputDialog.getText(self, "手動修改基準", "修改原因：")
        if not accepted:
            return
        try:
            self.baselineManager.set_manual(channel + 1, value, self.mappingIdentity(channel), self.sensorSerials.get(channel + 1, "Unknown SID"), self.currentSampleRate, self.filterSettings, reason.strip())
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "無法保存基準", str(exc))
            return
        self.updateBaselineRow(channel)

    def showBaselineSettings(self) -> None:
        dialog = BaselineSettingsDialog(self.mappings, self.baselineManager, self.filterSettings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        warning, focus = dialog.values()
        for slot, value in dialog.baseline_changes().items():
            channel = slot - 1
            previous = self.baselineManager.records.get(slot)
            serial = previous.sensor_serial if previous else self.sensorSerials.get(slot, "Manual mapping edit")
            if serial == "Unknown SID":
                serial = "Manual mapping edit"
            self.baselineManager.set_manual(
                slot, value, self.mappingIdentity(channel), serial,
                self.currentSampleRate, self.filterSettings, "Edited in baseline settings",
            )
        self.baselineManager.thresholds_enabled = True
        self.baselineManager.warning_percent = warning
        self.baselineManager.focus_percent = focus
        self.baselineManager.save()
        self.updateSensorRows()
        if dialog.import_source == "csv":
            self.importBaselineCsv()
        elif dialog.import_source == "database":
            self.importBaselineFromDatabase()

    def editFilterSettings(self) -> None:
        highpass, accepted = QInputDialog.getDouble(self, "EMG 濾波設定", "高通截止頻率 (Hz)：", self.filterSettings.highpass_hz, 0.1, 1000, 1)
        if not accepted:
            return
        lowpass, accepted = QInputDialog.getDouble(self, "EMG 濾波設定", "低通截止頻率 (Hz)：", self.filterSettings.lowpass_hz, highpass + 0.1, 10000, 1)
        if not accepted:
            return
        try:
            settings = FilterSettings(highpass, lowpass)
            settings.validate(self.currentSampleRate)
        except ValueError as exc:
            QMessageBox.warning(self, "濾波設定無效", str(exc))
            return
        self.filterSettings = settings
        self.baselineManager.filter_settings = {"highpass_hz": highpass, "lowpass_hz": lowpass, "notch_hz": None}
        self.baselineManager.save()
        self.updateSensorRows()

    def importEmgAnalysis(self) -> None:
        if self.emgAnalysisImportWorker is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "匯入 EMG 分析 CSV", self.pathEdit.text().strip(), "EMG CSV (*.csv)")
        if not filename:
            return
        path = Path(filename)
        baselines = {str(slot): asdict(record) for slot, record in self.baselineManager.records.items()}
        self.pendingAutoAngleAnalysis = False
        self.angleEmgPath = None
        self.angleAnalysisResult = None
        self.angleExportButton.setEnabled(False)
        self.updateAngleFileStatus()
        self.importEmgAnalysisButton.setEnabled(False)
        worker = EMGAnalysisImportWorker(path, list(self.mappings), baselines, asdict(self.collectionSubject), self.filterSettings,)
        self.emgAnalysisImportWorker = worker
        worker.completed.connect(self.emgAnalysisImported)
        worker.failed.connect(self.emgAnalysisImportFailed)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(self.emgAnalysisImportFinished)
        worker.start()

    def emgAnalysisImported(self, session: dict, filename: str) -> None:
        self.latestRideSession = session
        self.angleEmgPath = Path(filename)
        if self.anglePedalPath != pedalOutputPath(self.angleEmgPath):
            self.anglePedalPath = None
            if self.pedalSummarySource == "imported":
                self.summaryRecords = []
                self.refreshSummaryAnalysis()
        self.updateAngleFileStatus()
        self.angleAnalysisResult = None
        self.angleExportButton.setEnabled(False)
        self.collectedRideSession = None
        self.updateAngleFileStatus()
        self.refreshRideAnalysis()
        self.summaryTabs.setCurrentIndex(0)
        self.queueAngleAnalysis()

    def emgAnalysisImportFailed(self, message: str) -> None:
        QMessageBox.warning(self, "匯入 EMG 資料失敗", message)

    def emgAnalysisImportFinished(self) -> None:
        self.importEmgAnalysisButton.setEnabled(True)
        self.emgAnalysisImportWorker = None

    def startCalibrationStream(self) -> None:
        host = self.hostEdit.text().strip()
        if not host:
            QMessageBox.warning(self, "基準測量", "請輸入 Trigno SDK Server IP。")
            self.calibrationOnly = False
            return
        self.collectionError = None
        self.collectionSummary = None
        self.countdownStartedAt = None
        self.countdownStoppedAt = None
        self.countdownDeadline = None
        self.collectionOutput = None
        self.infoOutput = None
        self.collectionSubject = self.subjectInfo()
        self.calibrationRecording = self.trainerIsConnected or self.pedalIsConnected
        output = None
        self.trainerRecorder = None
        self.pedalRecorder = None
        self.infoRecorder = None
        self.trainerOutput = None
        self.pedalOutput = None
        directory_text = self.pathEdit.text().strip()
        directory = Path(directory_text).expanduser() if directory_text else None
        if directory is None or (directory.exists() and not directory.is_dir()):
            QMessageBox.warning(self, "基準測量", "請選擇有效的 CSV 輸出資料夾。")
            self.calibrationOnly = False
            return
        output = self.outputPathForCollection(directory)
        self.collectionOutput = output
        self.trainerOutput = trainerOutputPath(output) if self.calibrationRecording and self.trainerIsConnected else None
        self.pedalOutput = pedalOutputPath(output) if self.calibrationRecording and self.pedalIsConnected else None
        self.infoOutput = infoOutputPath(output)
        self.infoRecorder = CollectionInfoRecorder(self.infoOutput, self.collectionSubject, output, self.trainerOutput)
        try:
            self.infoRecorder.start()
        except OSError as exc:
            self.infoRecorder = None
            self.calibrationOnly = False
            QMessageBox.critical(self, "基準測量", str(exc))
            return
        self.preprocessor = None
        self.rmsExtractor = None
        for history in self.histories:
            history.clear()
        self.rebuildPlots()
        self.sampleLabel.setText("0 samples")
        self.streamWorker = StreamWorker(host, output, self.mappings)
        self.streamWorker.status_changed.connect(self.streamStatusChanged)
        self.streamWorker.sensor_states_ready.connect(self.updateSensorStates)
        self.streamWorker.sample_rate_ready.connect(self.emgRateReady)
        self.streamWorker.frames_ready.connect(self.framesReceived)
        self.streamWorker.collection_completed.connect(self.collectionCompleted)
        self.streamWorker.failed.connect(self.streamFailed)
        self.streamWorker.finished.connect(self.streamFinished)
        self.calibrationLabel.setText("基準測量：0 / 20 秒（前 10 秒捨棄，後 10 秒計算 RMS）")
        self.calibrationLabel.show()
        self.setStreaming(True)
        self.streamWorker.start()

    def framesReceived(self, frames: np.ndarray) -> None:
        if frames.ndim != 2 or frames.shape[1] != CHANNEL_COUNT:
            return
        activeChannels = [channel for channel, active in enumerate(self.sensorActive) if active]
        if not activeChannels:
            return
        for channel in activeChannels:
            self.histories[channel].extend(frames[:, channel].tolist())
        if self.preprocessor is not None and self.rmsExtractor is not None:
            filtered = self.preprocessor.process(frames)
            if self.calibrationSession is not None:
                self.calibrationSession.add(filtered)
                self.calibrationLabel.setText(f"基準測量：{self.calibrationSession.progress_seconds:.1f} / 20 秒（前 10 秒捨棄）")
                if self.calibrationSession.complete:
                    self.finishBaselineCalibration()
            else:
                rms_values = self.rmsExtractor.add(filtered)
                for channel, current in rms_values.items():
                    if channel in activeChannels:
                        self.updateBaselineRow(channel, current)
                if self.rideSession is not None and self.rideTime() - self.lastEmgAnalysisAt >= 0.2:
                    stamp = self.rideTime()
                    self.lastEmgAnalysisAt = stamp
                    self.rideSession["sample_rate_hz"] = self.currentSampleRate
                    for channel in activeChannels:
                        current = rms_values.get(channel)
                        record = self.baselineManager.records.get(channel + 1)
                        compatible = record is not None and self.baselineManager.compatible(
                            record, self.mappingIdentity(channel), self.sensorSerials.get(channel + 1, "Unknown SID"),
                            self.currentSampleRate, self.filterSettings)
                        comparison = compare_rms(current, record.rms_mv if record is not None else None)
                        if record is not None and not compatible:
                            comparison["quality"] = "基準不相容"
                        add_point(self.rideSession, "emg", {"time_s": stamp, "slot": channel + 1,
                            "rms_mv": current, **comparison})
                        mapping = self.mappings[channel]
                        percent = comparison.get("percent")
                        alert = "NONE"
                        if isinstance(percent, (int, float)):
                            if abs(percent) >= self.baselineManager.focus_percent:
                                alert = "RED"
                            elif abs(percent) >= self.baselineManager.warning_percent:
                                alert = "YELLOW"
                            else:
                                alert = "NORMAL"
                        self.databaseAddSample("emg", stamp, {
                            "muscle_name": f"{mapping.chinese_name} ({mapping.abbreviation})",
                            "rms_mv": current, "base_rms_mv": record.rms_mv if record else None,
                            "deviation_pct": percent, "alert_status": alert,
                            "quality_status": comparison.get("quality", "VALID")})
        self.sampleLabel.setText(f"{len(self.histories[activeChannels[0]]):,} samples in view")

    def emgRateReady(self, sampleRate: float, samplesPerFrame: int, frameInterval: float) -> None:
        self.currentSampleRate = sampleRate
        try:
            self.preprocessor = EMGPreprocessor(CHANNEL_COUNT, sampleRate, self.filterSettings)
            self.rmsExtractor = RMSFeatureExtractor(CHANNEL_COUNT, sampleRate)
        except ValueError as exc:
            self.preprocessor = None
            self.rmsExtractor = None
            self.calibrationLabel.setText(f"RMS 未啟用：{exc}")
        self.emgRateLabel.setText(f"EMG SDK 頻率：{sampleRate:.3f} Hz · {samplesPerFrame} samples/frame")

    def finishBaselineCalibration(self) -> None:
        session = self.calibrationSession
        if session is None:
            return
        saved, invalid, saved_slots = [], [], []
        for channel in session.channels:
            rms = session.rms_mv(channel)
            if rms is None or rms <= 1e-9:
                invalid.append(f"S{channel + 1:02d}")
                continue
            self.baselineManager.set_measured(channel + 1, rms, self.mappingIdentity(channel), self.sensorSerials.get(channel + 1, "Unknown SID"), self.currentSampleRate, self.filterSettings)
            saved.append(f"S{channel + 1:02d}")
            saved_slots.append(channel + 1)
        try:
            self.baselineManager.save()
        except OSError as exc:
            QMessageBox.warning(self, "無法保存基準", str(exc))
        self.appendLog(f"基準測量 | 有效：{', '.join(saved) or '無'}；無效：{', '.join(invalid) or '無'}")
        self.calibrationLabel.setText(
            "基準測量完成" + ("（部分通道無效）" if invalid else "") if saved_slots else "基準測量未取得有效通道"
        )
        if saved_slots:
            self.saveDatabaseButton.setText("儲存基準進資料庫")
            self.discardButton.setText("捨棄本次基準")
            self.pendingBaselineRecords = {slot: self.baselineManager.records[slot] for slot in saved_slots}
            started_at = datetime.now()
            test_id = prefixed_id("TEST")
            # 量測設定（取樣率／濾波／SID）隨每筆基準上傳，存進 session_baseline 的
            # 對應欄位；不再塞進備註字串（舊 SQL Server 時期的 1000 字限制已不適用）。
            self.databasePendingSave = ({
                "test_id": test_id, "patient_id": self.collectionSubject.patientId,
                "name": self.collectionSubject.name, "sex": self.collectionSubject.gender,
                "action_type": "EMG 20 秒基準", "test_time": None,
                "resistance_level": self.resistanceSpin.value(), "has_baseline": True,
                "notes": self.baselineManager.protocol, "started_at": started_at,
                "baselines": self.uploadBaselineRecords(saved_slots),
            }, {"emg": [], "pedal": [], "trainer": []}, {
                "test_id": test_id, "test_time": 20, "status": "完成",
                "notes": self.baselineManager.protocol,
            })
        self.calibrationSession = None
        self.remainingSeconds = 0
        self.countdownTimer.stop()
        self.updateCountdownLabel()
        self.updateSensorRows()
        self.stopStream()
