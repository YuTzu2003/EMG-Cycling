from __future__ import annotations

from .components import QMessageBox, analysisOutputPath, analyze, asdict, new_session, save_session, time


class AnalysisMixin:

    def rideTime(self) -> float:
        return max(0.0, time.monotonic() - self.rideStartedAt)

    def beginRideAnalysis(self) -> None:
        """Prepare the recording state before a new collection begins."""
        self.saveDatabaseButton.setText("儲存並上傳")
        self.discardButton.setText("捨棄本次測試")
        self.latestPedalRecords = []
        for history in self.histories:
            history.clear()
        self.rebuildPlots()
        self.sampleLabel.setText("0 samples")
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
        if self.collectionOutput:
            path = analysisOutputPath(self.collectionOutput)
            try:
                session["aligned_1s"] = result["aligned"]
                save_session(path, session)
                self.appendLog(f"騎乘分析已保存：{path.name}")
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "無法保存分析", str(exc))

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
