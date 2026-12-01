from __future__ import annotations

from .components import (
    FluentThemeManager,
    QApplication,
    QColor,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPalette,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    Qt,
    SecondAggregator,
    UploadConfig,
    UploadError,
    UploadWriter,
    datetime,
    new_capture_id,
    np,
    pg,
    prefixed_id,
    time,
)
from dataclasses import asdict
from pathlib import Path

from pipeline.uploader import ping as pingServer

from .token_store import decode_secret, encode_secret

# QSettings 鍵；伺服器網址存明文、裝置 token 以 DPAPI 加密後存（見 token_store）。
_DB_URL_KEY = "database/server_url"
_DB_TOKEN_KEY = "database/token_enc"
_DEFAULT_SERVER_URL = "http://127.0.0.1:5000"


class DatabaseMixin:
    """Model B:收集端不連資料庫，改用 HTTP 把原始檔上傳到網站伺服器。

    設定頁的兩個欄位語意已改為「伺服器網址」與「裝置 token」。
    """

    def databaseConfig(self) -> UploadConfig:
        return UploadConfig(
            server_url=self.databaseServerEdit.text().strip(),
            token=self.databasePasswordEdit.text().strip(),
        )

    def restoreDatabaseCredentials(self) -> None:
        """開機時把上次記住的伺服器網址與裝置 token 帶回欄位（設定一次就記住）。

        由 SetupUiMixin 在建立設定頁、兩個欄位都存在之後呼叫。``setText`` 不會觸發
        ``textEdited``，所以不會誤觸 ``databaseConnectionEdited`` 清掉連線狀態。
        """
        url = str(self.settings.value(_DB_URL_KEY, _DEFAULT_SERVER_URL)).strip()
        self.databaseServerEdit.setText(url or _DEFAULT_SERVER_URL)
        token = decode_secret(str(self.settings.value(_DB_TOKEN_KEY, "")))
        if token:
            self.databasePasswordEdit.setText(token)

    def persistDatabaseCredentials(self) -> None:
        """記住目前的伺服器網址與裝置 token（token 以 DPAPI 加密後存）。

        只在連線測試成功後呼叫，避免把打錯的 token 存起來。
        """
        self.settings.setValue(_DB_URL_KEY, self.databaseServerEdit.text().strip())
        token = self.databasePasswordEdit.text().strip()
        if token:
            self.settings.setValue(_DB_TOKEN_KEY, encode_secret(token))
        else:
            self.settings.remove(_DB_TOKEN_KEY)

    def databaseConnectionEdited(self, *_args) -> None:
        self.activeDatabaseConfig = None
        self.patientSelectCombo.clear()
        self.patientSelectCombo.addItem("請先連線伺服器，再選擇受測者", None)
        self.patientSelectCombo.setEnabled(False)
        self.reloadPatientsButton.setEnabled(False)
        self.databaseStatusLabel.setText("伺服器設定已變更，請重新測試連線")
        self.setDatabaseConnectionState(False)

    def testDatabaseConnection(self) -> None:
        config = self.databaseConfig()
        if not config.is_complete:
            self.activeDatabaseConfig = None
            self.databaseStatusLabel.setText("請先填寫伺服器網址與裝置 token")
            self.setDatabaseConnectionState(False)
            return
        # 用較短的逾時測試連線，避免 UI 卡住
        probe = UploadConfig(server_url=config.server_url, token=config.token, timeout_s=10.0)
        try:
            info = pingServer(probe)
        except UploadError as exc:
            self.activeDatabaseConfig = None
            self.databaseStatusLabel.setText(f"連線失敗：{exc}")
            self.setDatabaseConnectionState(False)
            return
        self.activeDatabaseConfig = config
        self.persistDatabaseCredentials()  # 連線成功才記住，避免存到打錯的 token
        device = str(info.get("device") or "此裝置")
        self.databaseStatusLabel.setText(f"已連線伺服器；裝置：{device}（已記住此裝置設定，下次開啟免再輸入）")
        self.setDatabaseConnectionState(True)
        self.saveDatabaseButton.setEnabled(self.databasePendingSave is not None)
        self.loadDatabasePatients()
        if hasattr(self, "databaseComparePatientCombo"):
            self.loadDatabaseComparisonPatients()

    def loadDatabasePatients(self) -> None:
        if self.patientListWorker is not None:
            return
        config = self.activeDatabaseConfig
        if config is None:
            return
        writer = UploadWriter(config)
        self.patientListWorker = writer
        self.databaseWriters.add(writer)
        self.reloadPatientsButton.setEnabled(False)
        writer.failed.connect(self.patientListFailed)
        writer.patients_loaded.connect(self.databasePatientsLoaded)
        writer.finished.connect(self.patientListFinished)
        writer.enqueue("patients")
        writer.enqueue("stop")
        writer.start()

    def patientListFailed(self, message: str) -> None:
        self.appendLog(f"受測者載入失敗：{message}")
        QMessageBox.warning(self, "受測者載入失敗", message)

    def databasePatientsLoaded(self, patients: list) -> None:
        if self.patientListWorker is None or self.patientListWorker.config != self.activeDatabaseConfig:
            return
        selected_id = self.patientIdEdit.text()
        self.patientSelectCombo.blockSignals(True)
        self.patientSelectCombo.clear()
        self.patientSelectCombo.addItem("請選擇受測者" if patients else "尚無受測者，請先在網頁新增", None)
        selected_index = 0
        for patient in patients:
            self.patientSelectCombo.addItem(f"{patient['name']} · {patient['patient_id']}", patient)
            if patient["patient_id"] == selected_id:
                selected_index = self.patientSelectCombo.count() - 1
        self.patientSelectCombo.setCurrentIndex(selected_index)
        self.patientSelectCombo.blockSignals(False)
        self.patientSelectCombo.setEnabled(True)
        self.selectDatabasePatient()

    def selectDatabasePatient(self, *_args) -> None:
        patient = self.patientSelectCombo.currentData() or {}
        self.patientIdEdit.setText(patient.get("patient_id", ""))
        self.patientNameEdit.setText(patient.get("name", ""))
        sex = patient.get("sex", "未指定")
        if self.genderCombo.findText(sex) < 0:
            self.genderCombo.addItem(sex)
        self.genderCombo.setCurrentText(sex)

    def patientListFinished(self) -> None:
        writer = self.patientListWorker
        self.patientListWorker = None
        if writer is not None:
            self.databaseWriters.discard(writer)
            writer.deleteLater()
        self.reloadPatientsButton.setEnabled(self.activeDatabaseConfig is not None)
        if self.activeDatabaseConfig is not None and writer is not None and writer.config != self.activeDatabaseConfig:
            self.loadDatabasePatients()

    def onMainTabChanged(self, index: int) -> None:
        if (self.tabs.widget(index) is self.comparisonTab
                and self.activeDatabaseConfig is not None
                and self.databaseComparePatientCombo.count() == 0):
            self.loadDatabaseComparisonPatients()

    def uploadBaselineRecords(self, slots: list[int] | None = None) -> dict:
        """本次測試套用的基準值，以 slot 為鍵（上傳用）。

        伺服器收到後才能算偏離百分比與警示色，並存進 ``session_baseline``，
        之後「從伺服器取得基準」才有東西可取。``mapping_name`` 一律用跨端慣例
        ``"{english_name}|{abbreviation}"``。
        """
        records: dict[str, dict] = {}
        wanted = None if slots is None else set(slots)
        for slot, record in self.baselineManager.records.items():
            if wanted is not None and slot not in wanted:
                continue
            if slot - 1 >= len(self.mappings) or not (record.rms_mv or 0) > 1e-9:
                continue
            payload = asdict(record)
            payload["mapping_name"] = self.mappingIdentity(slot - 1)
            payload["quality"] = "VALID"
            payload["yellow_dev_pct"] = self.baselineManager.warning_percent
            payload["red_dev_pct"] = self.baselineManager.focus_percent
            records[str(slot)] = payload
        return records

    def startDatabaseRecording(self) -> None:
        config = self.activeDatabaseConfig
        if config is None:
            self.appendLog("尚未上傳：請先在設定頁填好伺服器網址與裝置 token 並測試連線")
            return
        self.databaseLastTestId = None
        self.databaseTestId = prefixed_id("TEST")
        self.databaseStartedAt = datetime.now()
        self.databaseAggregator = SecondAggregator(self.databaseTestId, self.databaseStartedAt)
        baselines = self.uploadBaselineRecords()
        subject = self.collectionSubject
        payload = {"test_id": self.databaseTestId, "patient_id": subject.patientId, "name": subject.name,
            "sex": subject.gender, "action_type": "固定阻力騎乘", "test_time": None,
            "resistance_level": self.resistanceSpin.value(), "has_baseline": bool(baselines), "notes": "EMG Cycling Monitor",
            "started_at": self.databaseStartedAt, "baselines": baselines}
        self.databaseStartPayload = payload
        self.databaseBufferedRows = {"emg": [], "pedal": [], "trainer": []}
        self.databasePendingSave = None

    def databaseAddSample(self, kind: str, time_s: float, sample: dict) -> None:
        if self.databaseAggregator is None:
            return
        rows = self.databaseAggregator.add(kind, time_s, sample)
        if rows:
            self.databaseBufferedRows[kind].extend(rows)

    def finishDatabaseRecording(self, result: dict | None) -> None:
        aggregator, test_id = self.databaseAggregator, self.databaseTestId
        self.databaseAggregator = None
        self.databaseTestId = None
        if aggregator is None or test_id is None or self.databaseStartPayload is None:
            return
        for kind, rows in aggregator.flush_all().items():
            if rows:
                self.databaseBufferedRows[kind].extend(rows)
        pedal = (result or {}).get("pedal", {})
        trainer = (result or {}).get("trainer", {})
        def stat(group: dict, key: str, field: str = "mean"):
            value = group.get(key, {})
            return value.get(field) if isinstance(value, dict) else None
        avg_power = stat(pedal, "power_w") if stat(pedal, "power_w") is not None else stat(trainer, "power_watts")
        max_power = stat(pedal, "power_w", "max") if stat(pedal, "power_w", "max") is not None else stat(trainer, "power_watts", "max")
        avg_cadence = stat(pedal, "cadence_rpm") if stat(pedal, "cadence_rpm") is not None else stat(trainer, "cadence_rpm")
        distance_m = stat(trainer, "session_distance_meters", "max")
        elapsed = int(round(
            (self.countdownStoppedAt or time.monotonic()) - self.countdownStartedAt
        )) if self.countdownStartedAt is not None else int(round(self.rideTime()))
        status = "失敗" if self.collectionError else ("中斷" if self.collectionStoppedEarly else "完成")
        finish_payload = {"test_id": test_id, "test_time": elapsed, "status": status,
            "avg_power_w": avg_power, "max_power_w": max_power,
            "avg_cadence_rpm": avg_cadence, "distance_km": None if distance_m is None else distance_m / 1000,
            "left_balance_pct": stat(pedal, "left_balance_percent"),
            "right_balance_pct": None if stat(pedal, "left_balance_percent") is None else 100 - stat(pedal, "left_balance_percent"),
            "notes": self.collectionError or ""}
        self.databasePendingSave = (self.databaseStartPayload, self.databaseBufferedRows, finish_payload)
        self.databaseStartPayload = None
        self.saveDatabaseButton.setEnabled(self.activeDatabaseConfig is not None)
        self.appendLog("本次測試待確認；按「儲存並上傳」或「捨棄本次測試」")

    def collectedRawFiles(self) -> dict:
        """本次測試已寫在本機的原始 CSV（上傳用）。

        原始檔由 StreamWorker / CsvRecorder 在收集時就寫到磁碟，所以即使上傳失敗
        也不會丟資料，可以稍後重傳。
        """
        candidates = {
            "emg": getattr(self, "collectionOutput", None),
            "pedal": getattr(self, "pedalOutput", None),
            "trainer": getattr(self, "trainerOutput", None),
        }
        found = {}
        for kind, path in candidates.items():
            if path is None:
                continue
            path = Path(path)
            if path.is_file() and path.stat().st_size > 0:
                found[kind] = path
        return found

    def saveCurrentTestToDatabase(self) -> None:
        """把本次測試的原始檔上傳到網站伺服器（收集端不直連資料庫）。"""
        pending = self.databasePendingSave
        config = self.activeDatabaseConfig
        if pending is None or config is None or self.rideSession is not None or self.bikeOnlySession or self.currentTestDecision is not None:
            return
        if self.databaseWriter is not None and self.databaseWriter.isRunning():
            return
        start_payload, _rows_by_kind, _finish_payload = pending
        patient_code = str(start_payload.get("patient_id") or "").strip()
        if not patient_code:
            self.appendLog("上傳略過：本次測試沒有受測者編號")
            QMessageBox.warning(self, "缺少受測者", "請先選擇受測者再上傳。")
            return
        files = self.collectedRawFiles()
        if not files:
            self.appendLog("上傳略過：找不到本次測試的原始 CSV")
            QMessageBox.warning(self, "找不到原始檔",
                                "本次測試沒有可上傳的原始 CSV。\n請確認收集前已設定輸出路徑。")
            return
        # 用測試編號當 capture_id，重傳時伺服器會判定為同一次測試（冪等）
        capture_id = str(start_payload.get("test_id") or new_capture_id())
        writer = UploadWriter(config)
        self.databaseWriter = writer
        self.databaseWriters.add(writer)
        self.currentTestDecision = "saving"
        self.saveDatabaseButton.setEnabled(False)
        self.discardButton.setEnabled(False)
        self.appendLog(f"開始上傳原始檔（{'、'.join(sorted(files))}）；capture_id {capture_id}")
        writer.connected.connect(lambda name: self.appendLog(f"已連線 {name}；正在上傳 {capture_id}"))
        writer.failed.connect(lambda message: self.databaseSaveFailed(message))
        writer.completed.connect(lambda message: self.databaseSaveCompleted(start_payload, message))
        writer.finished.connect(lambda: self.databaseWriterFinished(writer))
        writer.start()
        writer.enqueue("upload", {"patient_code": patient_code, "capture_id": capture_id,
                                  "files": files,
                                  "baselines": start_payload.get("baselines") or {},
                                  "action_type": start_payload.get("action_type")})
        writer.enqueue("stop")

    def databaseSaveFailed(self, message: str) -> None:
        self.currentTestDecision = None
        self.appendLog(f"上傳失敗：{message}（原始檔仍在本機，可重試）")
        self.saveDatabaseButton.setEnabled(True)
        self.discardButton.setEnabled(True)
        if self.pendingBaselineRecords is not None:
            self.calibrationLabel.setText("基準測量已存至本機；上傳失敗，可重試或捨棄。")
        QMessageBox.warning(self, "上傳失敗",
                            f"{message}\n\n原始檔已存在本機，沒有遺失。可以稍後再按「儲存」重傳。")

    def databaseSaveCompleted(self, start_payload: dict, message: str) -> None:
        self.appendLog(message)
        is_baseline = start_payload.get("action_type") == "EMG 20 秒基準"
        self.currentTestDecision = "saved"
        self.databasePendingSave = None
        self.pendingBaselineRecords = None
        self.previousBaselineRecords = None
        self.decisionBeforeCalibration = None
        self.databaseLastTestId = start_payload["test_id"]
        if is_baseline:
            self.calibrationLabel.setText("基準測量原始檔已上傳伺服器。")
        else:
            self.databaseComparePendingPatient = start_payload["patient_id"]
            self.databaseComparePendingTestId = start_payload["test_id"]
        QMessageBox.information(self, "上傳成功",
                                f"本次{'基準測量' if is_baseline else '測試'}的原始檔已上傳伺服器並入庫。\n"
                                f"可在網站查看分析與下載原始資料。")

    def databaseWriterFinished(self, writer: UploadWriter) -> None:
        """Retain every writer until its QThread has actually exited."""
        discard_test_id = self.databaseDiscardAfterWriter.pop(writer, None)
        self.databaseWriters.discard(writer)
        if self.databaseWriter is writer:
            self.databaseWriter = None
        writer.deleteLater()
        self.saveDatabaseButton.setEnabled(
            self.currentTestDecision is None and self.databasePendingSave is not None
            and self.activeDatabaseConfig is not None
        )
        self.discardButton.setEnabled(
            self.currentTestDecision is None
            and (self.collectedRideSession is not None or self.pendingBaselineRecords is not None)
        )
        if self.databaseComparePendingTestId:
            self.loadDatabaseComparisonPatients()
        if discard_test_id:
            self.startDatabaseDiscardWorker(discard_test_id)

    def startDatabaseDiscardWorker(self, test_id: str) -> None:
        """Model B:捨棄只清本機狀態。

        收集端不連資料庫，所以沒有「直接從資料庫刪除」這件事。沒上傳過的測試
        捨棄後就不會進伺服器；已經上傳過的，請在網站上刪除那筆測試。
        """
        self.appendLog(f"已捨棄本次測試（{test_id}）；本機原始檔保留。"
                       "若這次已上傳過，請到網站刪除該筆測試。")

    def discardDatabaseRecording(self, active_writer: bool) -> None:
        """Discard active rows, or wait until a completed writer has drained."""
        test_id = self.databaseTestId or self.databaseLastTestId
        writer = self.databaseWriter
        self.databaseAggregator = None
        self.databaseStartPayload = None
        self.databaseBufferedRows = {"emg": [], "pedal": [], "trainer": []}
        self.databasePendingSave = None
        self.databaseTestId = None
        self.databaseLastTestId = None
        self.saveDatabaseButton.setEnabled(False)
        if not test_id:
            return
        if writer is not None and writer.isRunning():
            self.databaseDiscardAfterWriter[writer] = test_id
            return
        self.startDatabaseDiscardWorker(test_id)

    def _comparisonStore(self):
        """Model B:收集端不連資料庫，跨次比較改到網站做。"""
        self.comparisonStatusLabel.setText(
            "跨次比較已移到網站：請在網站的「比較」頁選兩次測試。"
            "（收集端不直連資料庫，只負責收集與上傳。）")
        return None

    def loadDatabaseComparisonPatients(self) -> None:
        selected_patient = self.databaseComparePendingPatient or self.databaseComparePatientCombo.currentData()
        store = self._comparisonStore()
        if store is None:
            return
        try:
            patients = store.list_patients_with_emg()
        except Exception as exc:
            self.comparisonStatusLabel.setText(f"無法讀取資料庫病人：{exc}")
            return
        finally:
            store.close()
        self.databaseComparePatientCombo.blockSignals(True)
        self.databaseComparePatientCombo.clear()
        for patient in patients:
            name = str(patient["name"] or "未填姓名")
            self.databaseComparePatientCombo.addItem(f'{patient["patient_id"]} · {name}（{patient["test_count"]} 次）', patient["patient_id"])
        selected_index = self.databaseComparePatientCombo.findData(selected_patient)
        if selected_index >= 0:
            self.databaseComparePatientCombo.setCurrentIndex(selected_index)
        self.databaseComparePatientCombo.blockSignals(False)
        if not patients:
            self.clearDatabaseComparisonCards()
            self.comparisonStatusLabel.setText("資料庫目前沒有可比較的 EMG RMS 量測紀錄。")
            return
        self.loadDatabaseComparisonSessions()

    @staticmethod
    def _databaseSessionLabel(session: dict) -> str:
        created = session.get("created_at")
        timestamp = created.strftime("%Y-%m-%d %H:%M") if isinstance(created, datetime) else "--"
        duration = session.get("test_time")
        duration_text = f"{int(duration)} 秒" if duration is not None else "時間未記錄"
        resistance = session.get("resistance_level")
        resistance_text = f"阻力 {float(resistance):g}" if resistance is not None else "阻力未記錄"
        test_id = str(session.get("test_id") or "")
        return f"{timestamp} ｜ {duration_text} ｜ {resistance_text} ｜ {test_id[-8:]}"

    def loadDatabaseComparisonSessions(self, *_args) -> None:
        patient_id = self.databaseComparePatientCombo.currentData()
        if not patient_id:
            return
        store = self._comparisonStore()
        if store is None:
            return
        try:
            sessions = store.list_emg_sessions(str(patient_id))
        except Exception as exc:
            self.comparisonStatusLabel.setText(f"無法讀取量測紀錄：{exc}")
            return
        finally:
            store.close()
        for combo in (self.databaseCompareACombo, self.databaseCompareBCombo):
            combo.blockSignals(True)
            combo.clear()
            for session in sessions:
                combo.addItem(self._databaseSessionLabel(session), session)
            combo.blockSignals(False)
        if len(sessions) < 2:
            self.clearDatabaseComparisonCards()
            self.comparisonStatusLabel.setText("此病人需要至少兩次含 RMS 資料的量測，才能比較。")
            return
        current_index = self.databaseCompareACombo.findData(
            next((session for session in sessions if session["test_id"] == self.databaseComparePendingTestId), None)
        )
        self.databaseCompareACombo.setCurrentIndex(current_index if current_index >= 0 else 0)
        self.databaseCompareBCombo.setCurrentIndex(1 if self.databaseCompareACombo.currentIndex() == 0 else 0)
        self.databaseComparePendingPatient = None
        self.databaseComparePendingTestId = None
        self.clearDatabaseComparisonCards()
        self.comparisonStatusLabel.setText("已載入兩次量測選項，請確認 A、B 與前後段秒數，再按「比較 RMS」顯示結果。")

    @staticmethod
    def _comparisonSide(muscle_name: str) -> str:
        name = muscle_name.upper().strip()
        if name.startswith("右") or "-R)" in name or name.endswith("-R"):
            return "R"
        if name.startswith("左") or "-L)" in name or name.endswith("-L"):
            return "L"
        return ""

    @staticmethod
    def _comparisonMean(points: list[dict], start: float, end: float) -> float | None:
        values = [float(point["rms_mv"]) for point in points if point["time_s"] is not None and start <= float(point["time_s"]) <= end and point["rms_mv"] is not None]
        return float(np.mean(values)) if values else None

    def clearDatabaseComparisonCards(self) -> None:
        self.databaseComparisonPlots = []
        for layout in self.databaseComparisonLayouts.values():
            while layout.count():
                item = layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            layout.addStretch()

    def refreshComparison(self) -> None:
        self.refreshDatabaseComparison()

    def refreshDatabaseComparison(self, *_args) -> None:
        first = self.databaseCompareACombo.currentData()
        second = self.databaseCompareBCombo.currentData()
        if not isinstance(first, dict) or not isinstance(second, dict):
            return
        if first["test_id"] == second["test_id"]:
            self.clearDatabaseComparisonCards()
            self.comparisonStatusLabel.setText("請選擇兩次不同的量測紀錄。")
            return
        store = self._comparisonStore()
        if store is None:
            return
        try:
            first_rows = store.load_emg_rms_series(first["test_id"])
            second_rows = store.load_emg_rms_series(second["test_id"])
        except Exception as exc:
            self.comparisonStatusLabel.setText(f"無法讀取 RMS 資料：{exc}")
            return
        finally:
            store.close()
        self.renderDatabaseComparison(first, second, first_rows, second_rows)

    def renderDatabaseComparison(self, first: dict, second: dict, first_rows: list[dict], second_rows: list[dict]) -> None:
        early, late = self.databaseCompareEarlySpin.value(), self.databaseCompareLateSpin.value()
        grouped: list[dict[str, list[dict]]] = []
        for rows in (first_rows, second_rows):
            by_muscle: dict[str, list[dict]] = {}
            for row in rows:
                name = str(row.get("muscle_name") or "").strip() or "未命名肌肉"
                by_muscle.setdefault(name, []).append(row)
            grouped.append(by_muscle)
        names = sorted(set(grouped[0]) | set(grouped[1]), key=lambda value: (self._comparisonSide(value), value))
        durations = [max((float(row["time_s"]) for row in rows if row.get("time_s") is not None), default=-1) for rows in (first_rows, second_rows)]
        invalid_windows = [label for label, duration in zip(("量測 A", "量測 B"), durations, strict=True) if duration + 1 < early or duration + 1 < late]
        self.clearDatabaseComparisonCards()
        if not names:
            self.comparisonStatusLabel.setText("選取的量測沒有可用 RMS 資料。")
            return
        for name in names:
            first_points, second_points = grouped[0].get(name, []), grouped[1].get(name, [])
            side = self._comparisonSide(name)
            if side not in self.databaseComparisonLayouts:
                continue
            first_end = max((float(point["time_s"]) for point in first_points if point.get("time_s") is not None), default=-1)
            second_end = max((float(point["time_s"]) for point in second_points if point.get("time_s") is not None), default=-1)
            first_early = self._comparisonMean(first_points, 0, early - 1) if first_end + 1 >= early else None
            second_early = self._comparisonMean(second_points, 0, early - 1) if second_end + 1 >= early else None
            first_late = self._comparisonMean(first_points, max(0, first_end - late + 1), first_end) if first_end + 1 >= late else None
            second_late = self._comparisonMean(second_points, max(0, second_end - late + 1), second_end) if second_end + 1 >= late else None
            status = []
            if not first_points:
                status.append("量測 A 無資料")
            if not second_points:
                status.append("量測 B 無資料")
            if first_end + 1 < early or second_end + 1 < early:
                status.append("前段時長不足")
            if first_end + 1 < late or second_end + 1 < late:
                status.append("後段時長不足")
            self.addDatabaseComparisonCard(side, name, first, second, first_early, second_early, first_late, second_late, first_points, second_points, "；".join(status) or "可比較")
        note = "；".join(invalid_windows) + " 的指定時段超過量測長度，請縮短秒數。" if invalid_windows else "每條曲線均保留各自完整量測時間，未拉伸或裁切。"
        self.comparisonStatusLabel.setText(f"病人 {self.databaseComparePatientCombo.currentData()} ｜ A：{self._databaseSessionLabel(first)} ｜ B：{self._databaseSessionLabel(second)}。{note}")
        self.comparisonNotes.setText("數值為 AvgRMSmV 的平均值，未除以個人基準值。缺少肌肉或 RMS 時顯示「無資料」，不以 0 代替。資料庫沒有保存取樣率與濾波參數，請確認兩次採用相同設定。")
        self.databaseComparisonTabs.setCurrentIndex(0 if self.databaseComparisonLayouts["R"].count() > 1 else 1)

    def addDatabaseComparisonCard(self, side: str, muscle_name: str, first: dict, second: dict, first_early: float | None, second_early: float | None, first_late: float | None, second_late: float | None, first_points: list[dict], second_points: list[dict], status: str) -> None:
        layout = self.databaseComparisonLayouts[side]
        card = QFrame()
        FluentThemeManager.set_property(card, "comparisonRole", "card")
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(18)

        numbers = QWidget()
        numbers.setMinimumWidth(370)
        numbers.setMaximumWidth(400)
        numbers_layout = QVBoxLayout(numbers)
        numbers_layout.setContentsMargins(0, 0, 0, 0)
        numbers_layout.setSpacing(6)
        numbers_layout.addWidget(QLabel(muscle_name, objectName="sectionTitle"))
        table = QTableWidget(2, 2)
        table.setHorizontalHeaderLabels(("量測 A 平均 RMS (mV)", "量測 B 平均 RMS (mV)"))
        table.setVerticalHeaderLabels((f"前 {self.databaseCompareEarlySpin.value()} 秒", f"後 {self.databaseCompareLateSpin.value()} 秒"))
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setMaximumWidth(400)
        table.setMinimumHeight(118)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(True)
        table.verticalHeader().setDefaultSectionSize(30)
        table.verticalHeader().setFixedWidth(66)

        def value_text(value: float | None) -> str:
            return "無資料" if value is None else f"{value:.4f} mV"

        for row_index, values in enumerate(((first_early, second_early), (first_late, second_late))):
            for column, value in enumerate(values):
                item = QTableWidgetItem(value_text(value))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(row_index, column, item)
        numbers_layout.addWidget(table)
        if status:
            numbers_layout.addWidget(QLabel(status, objectName="muted"))
        numbers_layout.addStretch(1)
        row.addWidget(numbers, 2)

        chart = QWidget()
        chart_layout = QVBoxLayout(chart)
        chart_layout.setContentsMargins(0, 0, 0, 0)
        chart_layout.setSpacing(5)
        tokens = FluentThemeManager.DARK if QApplication.instance().styleHints().colorScheme().name == "Dark" else FluentThemeManager.LIGHT
        series_colors = (tokens["brand_background"], tokens["danger"])

        def legend_item(color: str, text: str) -> QWidget:
            item = QWidget()
            item_layout = QHBoxLayout(item)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(5)
            swatch = QFrame()
            swatch.setFixedSize(11, 11)
            swatch_palette = swatch.palette()
            swatch_palette.setColor(QPalette.ColorRole.Window, QColor(color))
            swatch.setPalette(swatch_palette)
            swatch.setAutoFillBackground(True)
            item_layout.addWidget(swatch)
            item_layout.addWidget(QLabel(text, objectName="muted"))
            return item

        chart_header = QHBoxLayout()
        chart_header.setContentsMargins(2, 0, 2, 0)
        chart_header.setSpacing(8)
        chart_header.addWidget(QLabel(f"{muscle_name}｜完整 RMS 曲線", objectName="sectionTitle"))
        chart_header.addStretch(1)
        chart_header.addWidget(legend_item(series_colors[0], "量測 A"))
        chart_header.addSpacing(12)
        chart_header.addWidget(legend_item(series_colors[1], "量測 B"))
        chart_layout.addLayout(chart_header)
        plot = pg.PlotWidget()
        plot.setMinimumHeight(270)
        plot.setBackground("#ffffff")
        plot.setLabel("bottom", "量測開始後時間", units="s")
        plot.setLabel("left", "RMS", units="mV")
        plot.showGrid(x=True, y=True, alpha=0.16)
        plot.getViewBox().setDefaultPadding(0.0)
        for axis_name in ("left", "bottom"):
            axis = plot.getAxis(axis_name)
            axis.setPen("#667085")
            axis.setTextPen("#1f2937")
            axis.setStyle(tickTextOffset=8)
        max_x = 1.0
        plotted_values: list[float] = []
        series_specs = (
            (first_points, series_colors[0]),
            (second_points, series_colors[1]),
        )
        for points, color in series_specs:
            series = [(float(point["time_s"]), float(point["rms_mv"])) for point in points if point.get("time_s") is not None and point.get("rms_mv") is not None]
            if series:
                stride = max(1, len(series) // 1500)
                x, y = zip(*series[::stride])
                max_x = max(max_x, max(x))
                plotted_values.extend(y)
                plot.plot(x, y, pen=pg.mkPen(color, width=2.4))

        def fit_plot() -> None:
            plot.setXRange(0, max_x, padding=0.0)
            if not plotted_values:
                return
            low, high = min(plotted_values), max(plotted_values)
            padding = (high - low) * 0.08
            if padding == 0:
                padding = max(abs(high) * 0.08, 0.001)
            plot.setYRange(low - padding, high + padding, padding=0.0)

        self.attachPlotFitButton(plot.getPlotItem(), "完整 RMS 曲線", fit_plot)
        fit_plot()
        chart_layout.addWidget(plot, 1)
        row.addWidget(chart, 5)
        self.databaseComparisonPlots.append(plot)
        layout.insertWidget(max(0, layout.count() - 1), card)
