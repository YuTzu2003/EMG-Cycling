from __future__ import annotations
from .components import (CollectionInfoRecorder,FluentThemeManager,Path,QLabel,QMessageBox,QTimer,
    StreamWorker,SubjectInfo,analysisOutputPath,datetime,duplicateMappingSlots,infoOutputPath,
    math,np,pedalOutputPath,time,trainerOutputPath,)

class SessionMixin:

    def subjectInfo(self) -> SubjectInfo:
        return SubjectInfo(patientId=self.patientIdEdit.text().strip(),name=self.patientNameEdit.text().strip(),gender=self.genderCombo.currentText(),)

    def collectionSetupIsValid(self) -> bool:
        subject = self.subjectInfo()
        missing = []
        if not subject.patientId:
            missing.append("病人 ID")
        if not subject.name:
            missing.append("姓名")
        if missing:
            QMessageBox.warning(self,"缺少受測者資訊","請先連線資料庫並選擇受測者；新受測者請在網頁建立。",)
            self.tabs.setCurrentWidget(self.settingsTab)
            self.patientSelectCombo.setFocus()
            return False

        duplicates = duplicateMappingSlots(self.mappings)
        if duplicates:
            conflicts = "\n".join(f"{muscle.title()} ({side.upper() or '?' }): "+ ", ".join(f"S{slot:02d}" for slot in slots)
                for (muscle, side), slots in duplicates.items()
            )
            QMessageBox.warning(self,"重複肌肉對應","請先修正感測器對應，再開始收集：\n" + conflicts,)
            self.tabs.setCurrentWidget(self.settingsTab)
            return False
        return True

    def outputPathForCollection(self, directory: Path) -> Path:
        patientId = self.subjectInfo().patientId
        invalid = '\\/:*?"<>|'
        safeId = "".join(character for character in patientId if character not in invalid).strip()
        date = datetime.now().strftime("%Y%m%d")
        # Each test gets its own sub-folder under the chosen directory: "base" for a
        # baseline/calibration run (self.calibrationOnly), "record" for a formal run.
        # A repeated folder name is disambiguated with a parenthesised counter, e.g.
        # base, base(1), base(2) ...
        folderName = "base" if self.calibrationOnly else "record"
        testDirectory = directory / folderName
        duplicate = 1
        while testDirectory.exists():
            testDirectory = directory / f"{folderName}({duplicate})"
            duplicate += 1
        testDirectory.mkdir(parents=True, exist_ok=True)
        candidate = testDirectory / f"{safeId}_EMG_{date}.csv"
        suffix = 2
        while candidate.exists() or infoOutputPath(candidate).exists() or analysisOutputPath(candidate).exists() or (
            self.useTrainerCheck.isChecked() and self.trainerIsConnected and trainerOutputPath(candidate).exists()) or (
            self.usePedalCheck.isChecked() and self.pedalIsConnected and (
                pedalOutputPath(candidate).exists() or pedalOutputPath(candidate).with_suffix(".fit").exists())):
            candidate = testDirectory / f"{safeId}_EMG_{date}_{suffix:02d}.csv"
            suffix += 1
        return candidate

    def setStatusLabel(self, label: QLabel, text: str, state: str) -> None:
        label.setText(text)
        severity = {"idle": "info", "working": "warning", "connected": "success", "streaming": "info", "error": "danger"}[state]
        FluentThemeManager.set_property(label, "fluentSeverity", severity)

    def setEmgStatus(self, text: str, state: str) -> None:
        self.setStatusLabel(self.emgStatus, text, state)
        self.appendLog(f"EMG | {text}")

    def appendLog(self, message: str) -> None:
        if hasattr(self, "eventLog"):
            self.eventLog.appendPlainText(f"{datetime.now():%H:%M:%S}  {message}")

    def startStream(self) -> None:
        if self.databasePendingSave is not None:
            QMessageBox.information(self, "本次測試待確認", "請先按「儲存並上傳」或「捨棄本次測試」，再開始下一次測試。")
            return
        if self.databaseWriter is not None and self.databaseWriter.isRunning():
            QMessageBox.information(self, "資料庫儲存中", "請等待本次測試儲存完成。")
            return
        if self.calibrationOnly:
            self.startCalibrationStream()
            return
        if self.useGoProCheck.isChecked() and not (self.goproAddress or self.gopro2Address):
            # GoPro is optional. Do not prevent EMG/trainer/pedal collection
            # just because the camera was left checked without configuration.
            self.useGoProCheck.setChecked(False)
            self.goproStatusLabel.setText("尚未選擇 攝影機；本次將不錄影，其他資料照常收集")
            self.appendLog("攝影機 | no camera selected; collection continues without video")
        if not any((self.useEmgCheck.isChecked(), self.useTrainerCheck.isChecked(), self.usePedalCheck.isChecked(), self.useGoProCheck.isChecked())):
            QMessageBox.warning(self, "尚未選擇設備", "請在第一頁至少勾選一個本次要測試的設備。")
            self.tabs.setCurrentWidget(self.settingsTab)
            return
        if self.useGoProCheck.isChecked() and not (self.goproAddress or self.gopro2Address):
            QMessageBox.warning(self, "攝影機 尚未選擇", "請先在設定頁掃描 攝影機、點選它，並按「設定為 攝影機」。")
            self.tabs.setCurrentWidget(self.settingsTab)
            return
        if not self.useEmgCheck.isChecked():
            self.startBikeOnlySession()
            return
        if self.useTrainerCheck.isChecked() and not self.trainerIsConnected:
            QMessageBox.warning(self, "阻力計未連線", "請先連線阻力計，或取消勾選阻力計。")
            return
        if self.usePedalCheck.isChecked() and not self.pedalIsConnected:
            QMessageBox.warning(self, "踏板未連線", "請先連線踏板，或取消勾選踏板。")
            return
        host = self.hostEdit.text().strip()
        if not host:
            QMessageBox.warning(self, "缺少位址", "請輸入 SDK Server IP 位址。")
            return
        if not self.collectionSetupIsValid():
            return
        directoryText = self.pathEdit.text().strip()
        if not directoryText:
            QMessageBox.warning(self, "缺少輸出資料夾", "請選擇 CSV 輸出資料夾。")
            return
        directory = Path(directoryText).expanduser()
        if directory.exists() and not directory.is_dir():
            QMessageBox.warning(self, "輸出位置無效", "請選擇資料夾，而不是檔案。")
            return
        output = self.outputPathForCollection(directory)
        trainerOutput = trainerOutputPath(output)
        infoOutput = infoOutputPath(output)
        self.collectionSummary = None
        self.collectionError = None
        self.latestPedalRecords = []
        self.currentSessionSummaryButton.setEnabled(False)
        self.collectionOutput = output
        self.collectionSubject = self.subjectInfo()
        self.infoOutput = infoOutput
        self.trainerRecorder = None
        self.trainerOutput = trainerOutput if self.useTrainerCheck.isChecked() and self.trainerIsConnected else None
        self.pedalRecorder = None
        self.pedalOutput = pedalOutputPath(output) if self.usePedalCheck.isChecked() and self.pedalIsConnected else None
        self.infoRecorder = CollectionInfoRecorder(infoOutput, self.collectionSubject, output, self.trainerOutput)
        try:
            self.infoRecorder.start()
        except OSError as exc:
            self.infoRecorder = None
            QMessageBox.critical(self, "資訊檔輸出錯誤", str(exc))
            return
        self.beginRideAnalysis()
        self.collectionStoppedEarly = False
        self.startDatabaseRecording()
        self.emgRateLabel.setText("EMG 頻率：正在向 SDK 查詢…")
        self.streamWorker = StreamWorker(host, output, self.mappings)
        self.streamWorker.status_changed.connect(self.streamStatusChanged)
        self.streamWorker.connected.connect(lambda banner: self.emgStatus.setToolTip(banner))
        self.streamWorker.base_ready.connect(lambda serial: self.baseLabel.setText(f"Base: {serial}"))
        self.streamWorker.sensor_states_ready.connect(self.updateSensorStates)
        self.streamWorker.sample_rate_ready.connect(self.emgRateReady)
        self.streamWorker.collection_metadata_ready.connect(self.collectionMetadataReady)
        self.streamWorker.frames_ready.connect(self.framesReceived)
        self.streamWorker.collection_completed.connect(self.collectionCompleted)
        self.streamWorker.failed.connect(self.streamFailed)
        self.streamWorker.finished.connect(self.streamFinished)
        self.setStreaming(True)
        self.streamWorker.start()

    def startBikeOnlySession(self) -> None:
        """Record selected trainer/pedal data without starting the EMG SDK."""
        if not self.collectionSetupIsValid():
            return
        if self.useTrainerCheck.isChecked() and not self.trainerIsConnected:
            QMessageBox.warning(self, "阻力計未連線", "請先連線阻力計，或取消勾選阻力計。")
            return
        if self.usePedalCheck.isChecked() and not self.pedalIsConnected:
            QMessageBox.warning(self, "踏板未連線", "請先連線踏板，或取消勾選踏板。")
            return
        directoryText = self.pathEdit.text().strip()
        if not directoryText:
            QMessageBox.warning(self, "缺少輸出位置", "請選擇 CSV 輸出資料夾。")
            return
        directory = Path(directoryText).expanduser()
        if directory.exists() and not directory.is_dir():
            QMessageBox.warning(self, "輸出位置無效", "請選擇資料夾，而不是檔案。")
            return
        output = self.outputPathForCollection(directory)
        self.latestPedalRecords = []
        self.currentSessionSummaryButton.setEnabled(False)
        self.collectionOutput = output
        self.collectionSubject = self.subjectInfo()
        self.trainerOutput = trainerOutputPath(output) if self.useTrainerCheck.isChecked() else None
        self.pedalOutput = pedalOutputPath(output) if self.usePedalCheck.isChecked() else None
        self.infoOutput = infoOutputPath(output)
        self.infoRecorder = CollectionInfoRecorder(self.infoOutput, self.collectionSubject, output, self.trainerOutput)
        try:
            self.infoRecorder.start()
        except OSError as exc:
            self.infoRecorder = None
            QMessageBox.critical(self, "資料檔建立失敗", str(exc))
            return
        self.beginRideAnalysis()
        self.collectionStoppedEarly = False
        self.startDatabaseRecording()
        self.bikeOnlySession = True
        self.beginTrainerRecording()
        self.beginPedalRecording()
        self.beginGoProRecording()
        self.setStreaming(True)
        self.setEmgStatus("僅收集騎乘裝置資料", "streaming")
        self.startCountdown()

    def stopStream(self) -> None:
        if self.countdownMode == "collection" and self.countdownStartedAt is not None and self.countdownStoppedAt is None:
            self.countdownStoppedAt = time.monotonic()
        if self.remainingSeconds > 0:
            self.collectionStoppedEarly = True
        self.stopGoProRecording()
        # Freeze the independent cycling-device recordings at the user's stop
        # request.  Waiting for StreamWorker.finished() is unsafe: its queued
        # EMG frame signals can keep the GUI event loop busy while BLE telemetry
        # continues to arrive, causing Pedal/Trainer CSVs to outlive the EMG CSV.
        # The close methods are idempotent, so streamFinished() may still call
        # them as a normal cleanup fallback.
        self.closeTrainerRecording()
        self.closePedalRecording()
        if self.bikeOnlySession:
            self.finishBikeOnlySession()
            return
        if self.streamWorker:
            self.setEmgStatus("正在停止…", "working")
            self.stopButton.setEnabled(False)
            self.streamWorker.request_stop()

    def finishBikeOnlySession(self) -> None:
        self.countdownTimer.stop()
        self.stopGoProRecording()
        self.closeTrainerRecording()
        self.closePedalRecording()
        self.finishRideAnalysis()
        self.bikeOnlySession = False
        self.setStreaming(False)
        self.setEmgStatus("騎乘裝置資料收集完成", "connected")

    def streamStatusChanged(self, text: str) -> None:
        self.setEmgStatus(text, "streaming" if text == "串流中" else "working")
        if text == "串流中":
            # A live stream is also a verified SDK connection.  Retain this
            # state when collection stops normally.
            self.emgTested = True
            self.updateEmgConnectionIndicator()
        if text == "串流中" and (not self.calibrationOnly or self.calibrationRecording):
            self.beginTrainerRecording()
            self.beginPedalRecording()
            self.beginGoProRecording()
        if text == "串流中":
            if self.calibrationOnly:
                self.startCalibrationCountdown()
            else:
                self.startCountdown()

    def collectionMetadataReady(self, metadata: dict) -> None:
        if self.infoRecorder is None:
            return
        duration = self.configuredDurationSeconds()
        lines = [
            f"收集時間：{duration} 秒" if duration else "收集時間：手動停止",
            "測試肌肉：",
        ]
        lines.extend(
            "  {chinese_name}（{english_name}）".format(**channel)
            for channel in metadata["channels"]
        )
        lines.append("基準 RMS：")
        for channel in metadata["channels"]:
            record = self.baselineManager.records.get(channel["slot"])
            if record is None:
                value = "未設定"
            else:
                value = f"{record.rms_mv:.6f} mV"
            lines.append(f"  {channel['chinese_name']}：{value}")
        self.infoRecorder.append("EMG 資料", lines)

    def configuredDurationSeconds(self) -> int:
        return self.durationMinutesSpin.value() * 60 + self.durationSecondsSpin.value()

    def updateCountdownLabel(self) -> None:
        if self.remainingSeconds <= 0:
            if self.countdownMode != "calibration" and self.configuredDurationSeconds() <= 0:
                self.countdownLabel.hide()
                return
        self.countdownLabel.setText(f"剩餘 {max(0, self.remainingSeconds)} 秒")
        self.countdownLabel.show()

    def resetCountdownDisplay(self) -> None:
        if not self.countdownTimer.isActive():
            self.remainingSeconds = self.configuredDurationSeconds()
            self.updateCountdownLabel()

    def startCountdown(self) -> None:
        self.countdownMode = "collection"
        self.countdownStopsStream = True
        self.countdownStartedAt = time.monotonic()
        self.countdownStoppedAt = None
        self.rideStartedAt = self.countdownStartedAt
        if self.databaseAggregator is not None and self.databaseStartPayload is not None:
            self.databaseStartedAt = datetime.now()
            self.databaseAggregator.started_at = self.databaseStartedAt
            self.databaseStartPayload["started_at"] = self.databaseStartedAt
        self.remainingSeconds = self.configuredDurationSeconds()
        self.countdownDeadline = (
            self.countdownStartedAt + self.remainingSeconds if self.remainingSeconds > 0 else None
        )
        self.updateCountdownLabel()
        if self.remainingSeconds > 0:
            self.countdownTimer.start()

    def startCalibrationCountdown(self) -> None:
        """Show the fixed 20-second countdown without controlling capture."""
        self.countdownMode = "calibration"
        self.countdownStopsStream = False
        self.remainingSeconds = 20
        self.countdownDeadline = time.monotonic() + 20
        self.updateCountdownLabel()
        self.countdownTimer.start()

    def updateCountdown(self) -> None:
        self.remainingSeconds = max(0, math.ceil(self.countdownDeadline - time.monotonic())) if self.countdownDeadline is not None else max(0, self.remainingSeconds - 1)
        self.updateCountdownLabel()
        if self.remainingSeconds <= 0:
            self.countdownTimer.stop()
            if not self.countdownStopsStream:
                return
            self.appendLog("收集時間到，自動停止串流")
            self.stopStream()

    def collectionCompleted(self, samples: int, elapsed: float, sampleRate: float) -> None:
        self.collectionSummary = (samples, elapsed, sampleRate)
        self.emgRateLabel.setText(f"EMG SDK 頻率：{sampleRate:.3f} Hz · {samples:,} samples")
        output = self.collectionOutput.name if self.collectionOutput else "CSV"
        self.appendLog(f"EMG | 量測完成：{samples:,} samples，SDK 頻率 {sampleRate:.3f} Hz，已輸出 {output}")
        if self.infoRecorder:
            rms_values: dict[int, list[float]] = {}
            for point in (self.rideSession or {}).get("emg", []):
                slot, rms = point.get("slot"), point.get("rms_mv")
                if isinstance(slot, int) and isinstance(rms, (int, float)) and np.isfinite(rms):
                    rms_values.setdefault(slot, []).append(float(rms))
            rms_lines = ["EMG 肌肉 RMS 平均值："]
            for slot in sorted(rms_values):
                mapping = self.mappings[slot - 1]
                values = rms_values[slot]
                rms_lines.append(f"  {mapping.chinese_name}：{np.mean(values):.6f} mV")
            if len(rms_lines) == 1:
                rms_lines.append("  無足夠資料")
            self.infoRecorder.append("EMG 測試摘要", [
                f"EMG 樣本數：{samples}",
                f"EMG 收集時間：{elapsed:.1f} 秒",
                f"EMG RMS 記錄筆數：{sum(map(len, rms_values.values()))}",
                *rms_lines,
            ])

    def streamFailed(self, message: str) -> None:
        self.collectionError = message
        title = "CSV 輸出錯誤" if message.startswith("CSV 輸出失敗：") else "Trigno 串流錯誤"
        self.setEmgStatus(message, "error")
        if not message.startswith("CSV 輸出失敗："):
            self.setEmgConnectionState(False)
        QMessageBox.critical(self, title, message)

    def streamFinished(self) -> None:
        worker, self.streamWorker = self.streamWorker, None
        if worker:
            worker.deleteLater()
        self.countdownTimer.stop()
        self.stopGoProRecording()
        self.closeTrainerRecording()
        self.closePedalRecording()
        was_calibration = self.calibrationOnly
        if not was_calibration:
            self.finishRideAnalysis()
        if was_calibration:
            self.calibrationOnly = False
            self.calibrationRecording = False
            if self.collectionError and self.pendingBaselineRecords is not None:
                self.baselineManager.records = dict(self.previousBaselineRecords or {})
                self.pendingBaselineRecords = None
                self.databasePendingSave = None
                self.updateSensorRows()
            if self.pendingBaselineRecords is None:
                self.currentTestDecision = self.decisionBeforeCalibration
                self.previousBaselineRecords = None
                self.saveDatabaseButton.setText("儲存並上傳")
                self.discardButton.setText("捨棄本次測試")
            self.decisionBeforeCalibration = None
            self.setStreaming(False)
            if self.collectionError:
                self.calibrationLabel.setText("基準測量失敗；既有基準未變更")
            elif self.collectionOutput is not None and self.collectionOutput.is_file():
                self.appendLog(f"基準測量 | 原始 EMG 已存至：{self.collectionOutput}")
            return
        self.setStreaming(False)
        if self.collectionError:
            return
        if self.collectionSummary:
            samples, elapsed, sampleRate = self.collectionSummary
            output = self.collectionOutput.name if self.collectionOutput else "CSV"
            self.setEmgStatus(f"量測完成：{samples:,} samples · {sampleRate:.3f} Hz · 已輸出 {output}","connected",)
            return
        self.setEmgStatus("已停止", "idle")

    def closeEvent(self, event) -> None:  # noqa: N802
        # Every QThread must finish before its Python/Qt owner is destroyed.
        # In particular, a shared BLE scan can still be running during the
        # first few seconds after the application opens.
        for worker in (self.angleAnalysisWorker, self.angleExportWorker):
            if worker is not None and worker.isRunning():
                event.ignore()
                QTimer.singleShot(250, self.close)
                return
        if self.bluetoothScanWorker and self.bluetoothScanWorker.isRunning():
            self.bluetoothScanWorker.stop()
            if not self.bluetoothScanWorker.wait(3000):
                self.appendLog("Bluetooth scan is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return

        if self.testWorker and self.testWorker.isRunning():
            # ConnectionWorker uses a bounded socket timeout.  Waiting here
            # prevents a connection test from being destroyed mid-request.
            if not self.testWorker.wait(5000):
                self.appendLog("EMG connection test is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return

        if self.streamWorker and self.streamWorker.isRunning():
            self.streamWorker.request_stop()
            if not self.streamWorker.wait(6000):
                self.appendLog("EMG collection is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return
        if self.goproWorker and self.goproWorker.isRunning():
            self.goproWorker.request_disconnect()
            if not self.goproWorker.wait(5000):
                self.appendLog("攝影機 Bluetooth session is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return
        if self.gopro2Worker and self.gopro2Worker.isRunning():
            self.gopro2Worker.request_disconnect()
            if not self.gopro2Worker.wait(5000):
                self.appendLog("攝影機 2 Bluetooth session is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return
        if self.goproDownloadWorker and self.goproDownloadWorker.isRunning():
            self.appendLog("攝影機 video download is still running; close delayed")
            event.ignore()
            QTimer.singleShot(250, self.close)
            return
        if self.goproMediaListWorker and self.goproMediaListWorker.isRunning():
            self.appendLog("攝影機 media list is still loading; close delayed")
            event.ignore()
            QTimer.singleShot(250, self.close)
            return
        if self.goproWifiWorker and self.goproWifiWorker.isRunning():
            self.appendLog("攝影機 Wi-Fi connection is still running; close delayed")
            event.ignore()
            QTimer.singleShot(250, self.close)
            return
        if self.bikeOnlySession:
            self.finishBikeOnlySession()
        if self.trainerWorker.isRunning():
            self.trainerWorker.stopWorker()
            if not self.trainerWorker.wait(6000):
                self.appendLog("Resistance-meter worker is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return
        if self.pedalWorker.isRunning():
            self.pedalWorker.stopWorker()
            if not self.pedalWorker.wait(6000):
                self.appendLog("Pedal worker is still stopping; close delayed")
                event.ignore()
                QTimer.singleShot(150, self.close)
                return
        for writer in tuple(self.databaseWriters):
            if writer.isRunning():
                writer.enqueue("stop")
                if not writer.wait(5000):
                    self.appendLog("Database writer is still stopping; close delayed")
                    event.ignore()
                    QTimer.singleShot(150, self.close)
                    return
        event.accept()
