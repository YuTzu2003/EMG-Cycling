from __future__ import annotations

from .components import (
    BikeTelemetry,
    CHANNEL_COUNT,
    CalibrationSession,
    ConnectionWorker,
    CyclingDeviceScanWorker,
    FluentThemeManager,
    GoProCommandWorker,
    GoProDownloadWorker,
    GoProMediaListWorker,
    GoProResult,
    GoProWifiConnectWorker,
    NumericRange,
    Path,
    PedalCsvRecorder,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTimer,
    Qt,
    TrainerCsvRecorder,
    add_point,
    analysisOutputPath,
    exportPedalFit,
    pedal_summary_lines,
    save_session,
    summarize_pedal_records,
    time,
)


class DevicesMixin:

    def connectTrainerSignals(self) -> None:
        self.trainerWorker.ready.connect(self.trainerReady)
        self.trainerWorker.scanReady.connect(self.showTrainerDevices)
        self.trainerWorker.connected.connect(self.trainerConnected)
        self.trainerWorker.disconnected.connect(self.trainerDisconnected)
        self.trainerWorker.resistanceSet.connect(self.resistanceSet)
        self.trainerWorker.fixedResistanceSet.connect(self.fixedResistanceSet)
        self.trainerWorker.telemetryReceived.connect(self.updateTrainerTelemetry)
        self.trainerWorker.failed.connect(self.trainerFailed)

    def connectPedalSignals(self) -> None:
        self.pedalWorker.ready.connect(self.pedalReady)
        self.pedalWorker.devicesFound.connect(self.showPedalDevices)
        self.pedalWorker.connected.connect(self.pedalConnected)
        self.pedalWorker.disconnected.connect(self.pedalDisconnected)
        self.pedalWorker.dataReceived.connect(self.updatePedalTelemetry)
        self.pedalWorker.failed.connect(self.pedalFailed)

    def startInitialBluetoothScan(self) -> None:
        if (self.initialBluetoothScanStarted or not self.trainerBluetoothReady or not self.pedalBluetoothReady):
            return
        self.initialBluetoothScanStarted = True
        self.scanCyclingDevices()

    def scanPedal(self) -> None:
        self.scanCyclingDevices()

    def assignScannedDevice(self, address: str, name: str, role: str) -> None:
        label = f"{name or 'Unknown device'} · {address}"
        if role == "阻力計":
            self.trainerDevices.clear()
            self.trainerDevices.addItem(label, address)
            self.trainerDevices.setCurrentIndex(0)
            self.appendLog(f"Device assignment | trainer: {label}")
        elif role == "踏板":
            if name.strip().upper().endswith(" R"):
                self.appendLog(f"Device assignment skipped | right pedal: {label}")
                return
            self.pedalDevices.clear()
            self.pedalDevices.addItem(label, address)
            self.pedalDevices.setCurrentIndex(0)
            self.appendLog(f"Device assignment | pedal: {label}")

    def cyclingScanFailed(self, message: str) -> None:
        self.setTrainerStatus(f"藍牙掃描失敗：{message}", "error")
        self.setPedalStatus(f"藍牙掃描失敗：{message}", "error")

    def finishCyclingScan(self) -> None:
        self.pedalScanInProgress = False
        self.scanTrainerButton.setEnabled(True)
        self.scanPedalButton.setEnabled(True)

    def finishPedalScan(self) -> None:
        self.pedalScanInProgress = False
        self.scanPedalButton.setEnabled(True)

    def autoConnectPedal(self) -> None:
        """Compatibility hook: background Bluetooth scanning is intentionally disabled."""
        return

    def showPedalDevices(self, devices: list[tuple[str, str]]) -> None:
        self.pedalDevices.clear()
        # P715's left pedal is the Bluetooth master.  A name ending in "R"
        # identifies the right pedal, which should not be selected on its own.
        devices.sort(key=lambda device: (device[1].strip().upper().endswith(" R"), device[1]))
        p715Devices = [name for _address, name in devices if name.upper().startswith("P715")]
        onlyRightPedal = bool(p715Devices) and all(name.strip().upper().endswith(" R") for name in p715Devices)
        for address, name in devices:
            self.pedalDevices.addItem(f"{name} · {address}", address)
        remembered = next((index for index, (address, _name) in enumerate(devices) if address == self.savedPedalAddress), None)
        if remembered is not None and not self.pedalIsConnected:
            self.pedalDevices.setCurrentIndex(remembered)
            self.setPedalStatus("已找到記憶的踏板，正在自動連線…", "working")
            self.setPedalStatus("已選取記憶的踏板，請按「連線」。", "idle")
            return
        if onlyRightPedal:
            self.setPedalStatus("只找到右踏板（R）；請喚醒左踏板，並選擇沒有 R 的裝置", "working")
        else:
            self.setPedalStatus(f"找到 {len(devices)} 個藍牙裝置，請選擇沒有 R 的踏板連線" if devices else "找不到藍牙裝置；請確認踏板已喚醒","idle",)

    def pedalAddress(self) -> str:
        address = self.pedalDevices.currentData()
        return str(address) if address else self.pedalDevices.currentText().strip().rsplit("·", 1)[-1].strip()

    def connectPedal(self) -> None:
        address = self.pedalAddress()
        if not address:
            QMessageBox.warning(self, "缺少踏板位址", "請先掃描藍牙裝置或輸入 Bluetooth MAC 位址。")
            return
        name = self.pedalDevices.currentText().rsplit("·", 1)[0].strip().upper()
        if name.startswith("P715") and name.endswith(" R"):
            QMessageBox.warning(self, "請選左踏板", "請選擇不帶 R 的踏板（左側主踏板）。右踏板會由左踏板自動連線。")
            return
        self.setPedalStatus("正在連線踏板…", "working")
        self.connectPedalButton.setEnabled(False)
        self.pedalWorker.connectDevice(address)

    def pedalConnected(self, address: str) -> None:
        self.pedalIsConnected = True
        self.savedPedalAddress = address
        self.settings.setValue("pedal/address", address)
        self.setPedalConnectionState(True)
        self.setPedalStatus(f"踏板已連線：{address}", "connected")
        self.pedalTelemetryLabel.setText("踏板功率資訊：等待踩踏…")

    def pedalDisconnected(self) -> None:
        self.pedalIsConnected = False
        self.setPedalConnectionState(False)
        self.connectPedalButton.setEnabled(True)
        self.setPedalStatus("踏板已中斷", "idle")

    def pedalFailed(self, message: str) -> None:
        self.pedalIsConnected = False
        self.setPedalConnectionState(False)
        self.connectPedalButton.setEnabled(True)
        self.setPedalStatus(f"踏板錯誤：{message}", "error")

    def setPedalStatus(self, text: str, state: str) -> None:
        self.setStatusLabel(self.pedalStatus, text, state)
        self.appendLog(f"踏板 | {text}")

    def setPedalConnectionState(self, connected: bool) -> None:
        self.setConnectionIndicator(self.pedalConnectionLabel, "踏板", connected)
        if connected and hasattr(self, "pedalTelemetryLabel"):
            self.pedalTelemetryLabel.setToolTip("踏板已連線")

    def refreshConnectionStates(self) -> None:
        """Catch silent BLE link loss even when no telemetry is arriving."""
        trainer = self.trainerWorker.trainer
        trainerConnected = bool(trainer and trainer.client and trainer.client.is_connected)
        if self.trainerIsConnected and not trainerConnected:
            self.trainerDisconnected()
        pedal = self.pedalWorker.client
        pedalConnected = bool(pedal and pedal.is_connected)
        if self.pedalIsConnected and not pedalConnected:
            self.pedalDisconnected()
        # Unlike BLE devices, the short-lived EMG connection test has already
        # ended by the time this timer runs.  Preserve that test result while
        # still giving an active stream precedence in the header.
        self.updateEmgConnectionIndicator()

    def updatePedalTelemetry(self, data: dict) -> None:
        power, cadence, left = data["power_w"], data["cadence_rpm"], data["left_balance_percent"]
        # Power and cadence are shared cycling metrics; P715 takes precedence
        # when it is connected, while the trainer remains the speed/distance source.
        self.bikeMetricValues["power"].setText(f"{power:.0f}")
        if cadence is not None:
            self.bikeMetricValues["cadence"].setText(f"{cadence:.0f}")
        if left is not None:
            self.pedalMetricValues["left"].setText(f"{left:.1f}")
            self.pedalMetricValues["right"].setText(f"{100 - left:.1f}")
        fields = [f"功率 {power} W"]
        if cadence is not None:
            fields.append(f"踏頻 {cadence:.1f} rpm")
        if left is not None:
            fields.append(f"左右 {left:.1f}% / {100-left:.1f}%")
        self.pedalTelemetryLabel.setText("踏板功率資訊：" + " · ".join(fields))
        if self.rideSession is not None:
            point = {key: data.get(key) for key in ("power_w", "cadence_rpm", "left_balance_percent", "right_balance_percent", "left_power_w", "right_power_w", "crank_revolutions")}
            point["time_s"] = self.rideTime()
            add_point(self.rideSession, "pedal", point)
            point["quality_status"] = "VALID"
            self.databaseAddSample("pedal", point["time_s"], point)
        if self.pedalRecorder:
            try:
                self.pedalRecorder.append(data)
            except OSError as exc:
                self.appendLog(f"踏板 CSV 寫入失敗：{exc}")
                self.closePedalRecording()


    def resistanceSet(self, value: float) -> None:
        self.commandedNativeResistance = value
        self.nativeResistanceLabel.setText(f"原生阻力：{value:g}")
        self.setTrainerStatus(f"原生阻力已設定為 {value:g}", "connected")

    def adjustFixedResistance(self, direction: int) -> None:
        self.resistanceSpin.setValue(self.resistanceSpin.value() + direction * self.resistanceStepLevels)
        self.trainerWorker.setFixedResistanceLevel(self.resistanceSpin.value())

    def updateResistanceStep(self, step: int) -> None:
        self.resistanceStepLevels = step
        self.resistanceSpin.setSingleStep(step)
        self.decreaseResistanceButton.setText(f"− {step} 級")
        self.increaseResistanceButton.setText(f"+ {step} 級")

    def fixedResistanceSet(self, level: int, nativeResistance: float) -> None:
        self.commandedNativeResistance = nativeResistance
        self.nativeResistanceLabel.setText(f"原生阻力：{nativeResistance:g}（固定模式 · 等級 {level}/30）")
        self.bikeMetricValues["resistance"].setText(f"{nativeResistance:g}")
        self.setTrainerStatus(f"固定阻力等級 {level}/30：原生阻力 {nativeResistance:g}", "connected")

    def updateTrainerTelemetry(self, data: BikeTelemetry) -> None:
        if data.distanceMeters is not None:
            self.lastTrainerDistanceMeters = data.distanceMeters
        fields: list[str] = []
        if data.speedKph is not None:
            fields.append(f"速度 {data.speedKph:.1f} km/h")
        if data.cadenceRpm is not None:
            fields.append(f"踏頻 {data.cadenceRpm:.1f} rpm")
        if data.powerWatts is not None:
            fields.append(f"功率 {data.powerWatts} W")
        if data.heartRate is not None:
            fields.append(f"心率 {data.heartRate} bpm")
        if data.distanceMeters is not None:
            fields.append(f"距離 {data.distanceMeters / 1000:.2f} km")
        if data.resistance is not None:
            fields.append(f"原生阻力 {data.resistance:g}")
        self.trainerTelemetryLabel.setText("阻力計資訊：" + (" · ".join(fields) or "等待踩踏…"))
        if data.speedKph is not None:
            self.bikeMetricValues["speed"].setText(f"{data.speedKph:.1f}")
        if data.cadenceRpm is not None and not self.pedalIsConnected:
            self.bikeMetricValues["cadence"].setText(f"{data.cadenceRpm:.0f}")
        if data.powerWatts is not None and not self.pedalIsConnected:
            self.bikeMetricValues["power"].setText(f"{data.powerWatts}")
        sessionDistanceMeters = self.sessionDistanceMeters(data.distanceMeters)
        if sessionDistanceMeters is not None:
            self.bikeMetricValues["distance"].setText(f"{sessionDistanceMeters / 1000:.2f}")
        if data.resistance is not None:
            self.bikeMetricValues["resistance"].setText(f"{data.resistance:g}")
        if self.rideSession is not None:
            point = {
                "time_s": self.rideTime(), "resistance_level": self.resistanceSpin.value(),
                "resistance_native_commanded": self.commandedNativeResistance,
                "resistance_native_reported": data.resistance, "power_watts": data.powerWatts,
                "speed_kph": data.speedKph, "cadence_rpm": data.cadenceRpm,
                "heart_rate_bpm": data.heartRate, "session_distance_meters": sessionDistanceMeters,
                "energy_kcal": data.energyKcal}
            add_point(self.rideSession, "trainer", point)
            self.databaseAddSample("trainer", point["time_s"], {
                "distance_km": None if sessionDistanceMeters is None else sessionDistanceMeters / 1000,
                "speed_kph": data.speedKph, "power_w": data.powerWatts, "cadence_rpm": data.cadenceRpm,
                "quality_status": "VALID"})
        if self.trainerRecorder:
            try:
                self.trainerRecorder.append(data,self.resistanceSpin.value(),self.commandedNativeResistance,sessionDistanceMeters,)
            except OSError as exc:
                self.appendLog(f"阻力計 CSV 輸出失敗：{exc}")
                self.trainerRecorder.close()
                self.trainerRecorder = None

    def resetBikeMetrics(self) -> None:
        for value in self.bikeMetricValues.values():
            value.setText("--")

    def beginCollectionDistance(self) -> None:
        """Start an isolated, plausibility-checked distance counter for this collection."""
        self.collectionDistanceBaselineMeters = self.lastTrainerDistanceMeters
        self.collectionLastTrainerDistanceMeters = self.lastTrainerDistanceMeters
        self.collectionDistanceMeters = 0
        self.collectionDistanceUpdatedAt = time.monotonic()
        self.distanceSessionActive = True
        self.bikeMetricValues["distance"].setText("0.00")

    def sessionDistanceMeters(self, totalDistanceMeters: int | None) -> int | None:
        if totalDistanceMeters is None:
            return self.collectionDistanceMeters
        if not self.distanceSessionActive:
            return totalDistanceMeters

        now = time.monotonic()
        previous = self.collectionLastTrainerDistanceMeters
        if previous is None:
            self.collectionDistanceBaselineMeters = totalDistanceMeters
            self.collectionLastTrainerDistanceMeters = totalDistanceMeters
            self.collectionDistanceUpdatedAt = now
            return self.collectionDistanceMeters

        elapsed = max(0.1, now - (self.collectionDistanceUpdatedAt or now))
        increment = totalDistanceMeters - previous
        # 72 km/h plus a short notification allowance.  This is well above a
        # rehabilitation ride but filters a stale/corrupt FTMS distance packet.
        maximum_increment = max(12, int(elapsed * 20) + 4)
        if increment < 0:
            # Some trainers reset their total counter. Rebase without adding a
            # negative distance, then continue accumulating the same session.
            self.collectionLastTrainerDistanceMeters = totalDistanceMeters
            self.collectionDistanceUpdatedAt = now
            return self.collectionDistanceMeters
        if increment > maximum_increment:
            if now - self.lastDistanceRejectAt >= 5:
                self.appendLog(
                    f"已略略阻力計距離異常跳值：+{increment} m / {elapsed:.1f} s"
                )
                self.lastDistanceRejectAt = now
            self.collectionDistanceUpdatedAt = now
            return self.collectionDistanceMeters

        self.collectionLastTrainerDistanceMeters = totalDistanceMeters
        self.collectionDistanceUpdatedAt = now
        self.collectionDistanceMeters = (self.collectionDistanceMeters or 0) + increment
        return self.collectionDistanceMeters

    def scanTrainer(self) -> None:
        self.scanCyclingDevices()

    def showTrainerDevices(self, devices: list[tuple[str, str]]) -> None:
        current = self.trainerDevices.currentText()
        self.trainerDevices.clear()
        for address, name in devices:
            self.trainerDevices.addItem(f"{name} · {address}", address)
        if not devices:
            self.trainerDevices.setEditText(current)
        else:
            self.trainerDevices.setCurrentIndex(0)
        self.setTrainerStatus(f"掃描完成：找到 {len(devices)} 個裝置", "idle")

    def trainerAddress(self) -> str:
        data = self.trainerDevices.currentData()
        if data:
            return str(data)
        text = self.trainerDevices.currentText().strip()
        return text.rsplit("·", 1)[-1].strip()

    def connectTrainer(self) -> None:
        address = self.trainerAddress()
        if not address:
            QMessageBox.warning(self, "缺少藍牙位址", "請掃描後選擇阻力計，或輸入 MAC 位址。")
            return
        self.setTrainerStatus("正在連線…", "working")
        self.trainerWorker.connectDevice(address)

    def trainerConnected(self, info: dict) -> None:
        resistance: NumericRange = info["resistance"]
        nativeMinimum = resistance.minimum
        nativeMaximum = resistance.maximum
        self.resistanceSpin.setRange(0, 30)
        self.resistanceSpin.setValue(0)
        self.updateResistanceStep(1)
        self.resistanceRangeLabel.setText(f"設備原生阻力：{nativeMinimum:g}–{nativeMaximum:g}；第 0–30 級自動換算")
        self.setTrainerControls(True)
        self.trainerIsConnected = True
        self.commandedNativeResistance = info["nativeResistance"]
        self.setTrainerConnectionState(True)
        self.resetBikeMetrics()
        self.bikeMetricValues["resistance"].setText(f"{info['nativeResistance']:g}")
        self.setTrainerStatus(f"已連線：{info['address']}，控制權已取得", "connected")
        if info["telemetryEnabled"]:
            self.trainerTelemetryLabel.setText("阻力計資訊：等待踩踏…")
        else:
            self.trainerTelemetryLabel.setText("阻力計資訊：此設備未提供 Indoor Bike Data")

    def trainerDisconnected(self) -> None:
        self.setTrainerControls(False)
        self.trainerIsConnected = False
        self.setTrainerConnectionState(False)
        self.resetBikeMetrics()
        self.setTrainerStatus("阻力計已中斷連線", "idle")
        self.trainerTelemetryLabel.setText("阻力計資訊：--")

    def trainerFailed(self, message: str) -> None:
        self.setTrainerControls(False)
        self.trainerIsConnected = False
        self.setTrainerConnectionState(False)
        self.setTrainerStatus(f"阻力計錯誤：{message}", "error")
        if "藍牙目前未開啟" in message:
            QMessageBox.warning(self, "Bluetooth 未開啟", message)

    def setTrainerControls(self, connected: bool) -> None:
        self.decreaseResistanceButton.setEnabled(connected)
        self.increaseResistanceButton.setEnabled(connected)
        self.connectTrainerButton.setEnabled(not connected)

    def setTrainerStatus(self, text: str, state: str) -> None:
        self.setStatusLabel(self.trainerStatus, text, state)
        self.appendLog(f"trainer | {text}")

    def setTrainerConnectionState(self, connected: bool) -> None:
        self.setConnectionIndicator(self.trainerConnectionLabel, "阻力計", connected)

    def setGoProConnectionState(self, connected: bool, recording: bool = False) -> None:
        """Update the 攝影機 control state shown in the upper-right header."""
        self.goproIsConnected = connected
        if recording:
            # BLE write acknowledgement only confirms delivery to the camera;
            # this lightweight protocol has no encoding-state response.
            state, severity = "錄影指令已送出（未確認）", "warning"
            tooltip = "已送出開始錄影指令，正在等待攝影機的快門成功回覆。"
        elif connected:
            state, severity = "已連線（待命）", "success"
            tooltip = "已完成攝影機藍牙控制測試；開始收集時可直接同步開始錄影。"
        else:
            state, severity = "未連線", "danger"
            tooltip = "尚未建立可用的攝影機藍牙控制連線。"
        self.goproConnectionLabel.setText(f"● 攝影機 1：{state}")
        self.goproConnectionLabel.setToolTip(tooltip)
        FluentThemeManager.set_property(self.goproConnectionLabel, "fluentSeverity", severity)

    def setSecondGoProConnectionState(self, connected: bool, recording: bool = False) -> None:
        self.gopro2IsConnected = connected
        if recording:
            state, severity = "錄影指令已送出（未確認）", "warning"
        elif connected:
            state, severity = "已連線（待命）", "success"
        else:
            state, severity = "未連線", "danger"
        self.gopro2ConnectionLabel.setText(f"● 攝影機 2：{state}")
        FluentThemeManager.set_property(self.gopro2ConnectionLabel, "fluentSeverity", severity)

    def setDatabaseConnectionState(self, connected: bool) -> None:
        self.setConnectionIndicator(self.databaseConnectionLabel, "資料庫", connected)

    def setEmgConnectionState(self, tested: bool) -> None:
        """Record whether the Trigno SDK test has succeeded."""
        self.emgTested = tested
        self.updateEmgConnectionIndicator()

    def updateEmgConnectionIndicator(self) -> None:
        """Show the EMG lifecycle without mistaking an idle SDK for failure."""
        if self.streamWorker and self.streamWorker.isRunning():
            state, severity = "串流中", "info"
        elif self.emgTested:
            state, severity = "已測試（待收集）", "success"
        else:
            state, severity = "未連線", "danger"
        self.emgConnectionLabel.setText(f"● EMG：{state}")
        FluentThemeManager.set_property(self.emgConnectionLabel, "fluentSeverity", severity)

    @staticmethod
    def setConnectionIndicator(label: QLabel, name: str, connected: bool) -> None:
        state = "連線" if connected else "未連線"
        label.setText(f"● {name}：{state}")
        FluentThemeManager.set_property(label, "fluentSeverity", "success" if connected else "danger")

    def testGoProConnection(self) -> None:
        """Discover and connect to the camera without changing its recording state."""
        if self.goproAddress and self.goproAddress == self.gopro2Address:
            QMessageBox.warning(self, "攝影機 1", "兩個攝影機位置不能使用相同的藍牙位址。")
            return
        if self.gopro2Address and not self.goproAddress:
            QMessageBox.warning(self, "攝影機 1", "請先掃描並指定攝影機 1，避免連到攝影機 2。")
            return
        if self.goproWorker and self.goproWorker.isRunning():
            QMessageBox.information(self, "攝影機連線", "攝影機指令正在執行，請稍候。")
            return
        self.goproTestButton.setEnabled(False)
        self.goproDisconnectButton.setEnabled(True)
        self.goproStatusLabel.setText("正在以藍牙配對並驗證攝影機控制權限…")
        self.goproConnectionLabel.setText("● 攝影機：連線中")
        FluentThemeManager.set_property(self.goproConnectionLabel, "fluentSeverity", "warning")
        self.appendLog("攝影機 | pairing and verifying Bluetooth control…")
        # Keep this verified BLE session open.  Collection can then send the
        # shutter command immediately instead of reconnecting several seconds
        # later.
        worker = GoProCommandWorker("connect", self.goproAddress or None, self.goproIdentifier or None)
        self.goproWorker = worker
        worker.completed.connect(self.goProCommandCompleted)
        worker.failed.connect(lambda message: self.goProCommandFailed("verify", message))
        worker.diagnostic.connect(self.goProDiagnostic)
        worker.finished.connect(self.goProCommandFinished)
        worker.start()

    def disconnectGoPro(self) -> None:
        """Close the held BLE session without affecting other collection data."""
        if self.goproWorker and self.goproWorker.isRunning() and self.goproWorker.action == "connect":
            self.appendLog("攝影機 | disconnect requested")
            self.goproStatusLabel.setText("正在中斷攝影機藍牙連線…")
            self.goproDisconnectButton.setEnabled(False)
            self.goproWorker.request_disconnect()
            return
        self.setGoProConnectionState(False)
        self.goproDisconnectButton.setEnabled(False)
        self.goproStatusLabel.setText("攝影機已中斷")

    def testSecondGoProConnection(self) -> None:
        if not self.gopro2Address:
            QMessageBox.warning(self, "攝影機 2", "請先掃描並設定第二台攝影機。")
            return
        if self.gopro2Address == self.goproAddress:
            QMessageBox.warning(self, "攝影機 2", "兩個攝影機位置不能使用相同的藍牙位址。")
            return
        if self.gopro2Worker and self.gopro2Worker.isRunning():
            QMessageBox.information(self, "攝影機 2", "攝影機 2 的指令正在執行。")
            return
        self.gopro2TestButton.setEnabled(False)
        self.gopro2DisconnectButton.setEnabled(True)
        self.gopro2StatusLabel.setText("正在配對並測試攝影機 2…")
        self.gopro2ConnectionLabel.setText("● 攝影機 2：連線中")
        FluentThemeManager.set_property(self.gopro2ConnectionLabel, "fluentSeverity", "warning")
        worker = GoProCommandWorker("connect", self.gopro2Address, self.gopro2Identifier or None)
        self.gopro2Worker = worker
        worker.completed.connect(self.secondGoProCommandCompleted)
        worker.failed.connect(lambda message: self.secondGoProCommandFailed("verify", message))
        worker.diagnostic.connect(self.secondGoProDiagnostic)
        worker.finished.connect(self.secondGoProCommandFinished)
        worker.start()

    def disconnectSecondGoPro(self) -> None:
        worker = self.gopro2Worker
        if worker and worker.isRunning() and worker.action == "connect":
            self.gopro2StatusLabel.setText("正在中斷攝影機 2…")
            self.gopro2DisconnectButton.setEnabled(False)
            worker.request_disconnect()
            return
        self.setSecondGoProConnectionState(False)
        self.gopro2DisconnectButton.setEnabled(False)
        self.gopro2StatusLabel.setText("攝影機 2 已中斷")

    def downloadLatestGoProVideo(self) -> None:
        """Automatically join the 攝影機 AP, then download its latest MP4."""
        self.connectGoProWifiThen("latest")

    def chooseGoProVideoToDownload(self) -> None:
        """Automatically join the 攝影機 AP, then show the camera MP4 list."""
        self.connectGoProWifiThen("choose")

    def connectGoProWifiThen(self, action: str) -> None:
        """Switch Windows to the paired camera AP before a media operation."""
        if self.goproDownloadWorker and self.goproDownloadWorker.isRunning():
            QMessageBox.information(self, "攝影機 影片", "影片正在下載中。")
            return
        if (self.goproMediaListWorker and self.goproMediaListWorker.isRunning()) or (
            self.goproWifiWorker and self.goproWifiWorker.isRunning()
        ):
            return
        choices = []
        if self.goproWifiSsid and self.goproWifiPassword:
            choices.append((1, "攝影機 1"))
        if self.gopro2WifiSsid and self.gopro2WifiPassword:
            choices.append((2, "攝影機 2"))
        if not choices:
            QMessageBox.warning(self, "攝影機 Wi-Fi", "請先配對並測試攝影機，讓程式讀取 Wi-Fi 資訊。")
            return
        if len(choices) > 1:
            label, accepted = QInputDialog.getItem(
                self, "選擇下載來源", "從哪台攝影機下載影片？", [item[1] for item in choices], 0, False)
            if not accepted:
                return
            self.goproDownloadCameraNumber = next(number for number, name in choices if name == label)
        else:
            self.goproDownloadCameraNumber = choices[0][0]
        ssid, password = ((self.goproWifiSsid, self.goproWifiPassword)
                          if self.goproDownloadCameraNumber == 1 else
                          (self.gopro2WifiSsid, self.gopro2WifiPassword))
        self.goproDownloadButton.setEnabled(False)
        self.goproChooseVideoButton.setEnabled(False)
        self.goproWifiNextAction = action
        self.goproDownloadStatusLabel.setText("正在自動連線至攝影機 Wi-Fi…")
        self.appendLog(f"攝影機 {self.goproDownloadCameraNumber} | 正在連線至 Wi-Fi：{ssid}")
        worker = GoProWifiConnectWorker(ssid, password)
        self.goproWifiWorker = worker
        worker.connected.connect(self.goProWifiConnected)
        worker.failed.connect(self.goProWifiFailed)
        worker.finished.connect(self.goProWifiFinished)
        worker.start()

    def goProWifiConnected(self) -> None:
        action, self.goproWifiNextAction = self.goproWifiNextAction, None
        self.appendLog("攝影機 | Windows connected to 攝影機 Wi-Fi")
        if action == "latest":
            self.downloadGoProVideo(None)
            return
        self.goproDownloadStatusLabel.setText("已連上攝影機 Wi-Fi；正在讀取影片清單…")
        worker = GoProMediaListWorker()
        self.goproMediaListWorker = worker
        worker.completed.connect(self.goProMediaListReady)
        worker.failed.connect(self.goProMediaListFailed)
        worker.finished.connect(self.goProMediaListFinished)
        worker.start()

    def goProWifiFailed(self, message: str) -> None:
        self.goproWifiNextAction = None
        self.goproDownloadStatusLabel.setText("無法自動連上攝影機 Wi-Fi；請確認相機開機且在附近")
        self.appendLog(f"攝影機 | 自動連線 Wi-Fi 失敗：{message or 'Unknown error'}")

    def goProWifiFinished(self) -> None:
        worker, self.goproWifiWorker = self.goproWifiWorker, None
        if worker:
            worker.deleteLater()
        if not (self.goproDownloadWorker and self.goproDownloadWorker.isRunning()) and not (
            self.goproMediaListWorker and self.goproMediaListWorker.isRunning()
        ):
            self.goproDownloadButton.setEnabled(True)
            self.goproChooseVideoButton.setEnabled(True)

    def readGoProMediaList(self) -> None:
        """Fetch the list once Wi-Fi has been connected by the preceding worker."""
        if self.goproMediaListWorker and self.goproMediaListWorker.isRunning():
            return
        self.goproDownloadStatusLabel.setText("正在讀取 攝影機 影片清單…")
        self.appendLog("攝影機 | reading media list from the connected 攝影機 Wi-Fi")
        worker = GoProMediaListWorker()
        self.goproMediaListWorker = worker
        worker.completed.connect(self.goProMediaListReady)
        worker.failed.connect(self.goProMediaListFailed)
        worker.finished.connect(self.goProMediaListFinished)
        worker.start()

    def goProMediaListReady(self, videos: object) -> None:
        selections = list(videos)
        labels = [f"{folder}/{name}" for folder, name in selections]
        label, accepted = QInputDialog.getItem(
            self, "選擇 攝影機 影片", "MP4 影片：", labels, 0, False,
        )
        if not accepted:
            self.goproDownloadStatusLabel.setText("已取消選擇影片")
            return
        selection = selections[labels.index(label)]
        self.downloadGoProVideo(selection)

    def goProMediaListFailed(self, message: str) -> None:
        self.goproDownloadStatusLabel.setText("讀取影片清單失敗；請確認 Windows 已連上 攝影機 Wi-Fi")
        self.appendLog(f"攝影機 | 讀取影片清單失敗：{message or 'Unknown error'}")

    def goProMediaListFinished(self) -> None:
        worker, self.goproMediaListWorker = self.goproMediaListWorker, None
        if worker:
            worker.deleteLater()
        if not (self.goproDownloadWorker and self.goproDownloadWorker.isRunning()):
            self.goproDownloadButton.setEnabled(True)
            self.goproChooseVideoButton.setEnabled(True)

    def downloadGoProVideo(self, selection: tuple[str, str] | None) -> None:
        """Download one selected video, or the newest video when selection is None."""
        if self.goproDownloadWorker and self.goproDownloadWorker.isRunning():
            QMessageBox.information(self, "攝影機 影片", "影片正在下載中。")
            return
        output_directory = self.pathEdit.text().strip()
        if not output_directory:
            self.goproDownloadStatusLabel.setText("請先在「設定 → 資料輸出」選擇 CSV 與影片共用的資料夾")
            return
        root = Path(output_directory).expanduser()
        destination = root
        collision = "rename"
        if selection and (destination / selection[1]).exists():
            prompt = QMessageBox(self)
            prompt.setWindowTitle("同名 攝影機 影片")
            prompt.setText(f"{selection[1]} 已存在。要如何處理？")
            overwrite = prompt.addButton("覆寫", QMessageBox.ButtonRole.DestructiveRole)
            rename = prompt.addButton("重新命名", QMessageBox.ButtonRole.AcceptRole)
            skip = prompt.addButton("略過", QMessageBox.ButtonRole.RejectRole)
            prompt.exec()
            clicked = prompt.clickedButton()
            collision = "overwrite" if clicked is overwrite else "skip" if clicked is skip else "rename"
            if collision == "skip":
                self.goproDownloadStatusLabel.setText(f"已略過：{selection[1]}")
                self.goproDownloadButton.setEnabled(True)
                self.goproChooseVideoButton.setEnabled(True)
                return
        self.goproDownloadButton.setEnabled(False)
        self.goproChooseVideoButton.setEnabled(False)
        title = "選擇的影片" if selection else "最新影片"
        self.goproDownloadName = selection[1] if selection else "最新影片"
        self.goproDownloadStartedAt = time.monotonic()
        self.goproDownloadStatusLabel.setText(f"正在下載{title}…")
        self.appendLog(f"攝影機 | 正在從已連線的攝影機 Wi-Fi 下載{title}")
        worker = GoProDownloadWorker(destination, selection, collision)
        self.goproDownloadWorker = worker
        worker.file_started.connect(self.goProDownloadFileStarted)
        worker.progress.connect(self.goProDownloadProgress)
        worker.completed.connect(self.goProDownloadCompleted)
        worker.failed.connect(self.goProDownloadFailed)
        worker.finished.connect(self.goProDownloadFinished)
        worker.start()

    def goProDownloadFileStarted(self, name: str) -> None:
        self.goproDownloadName = name
        self.goproDownloadStatusLabel.setText(f"正在下載：{name}")

    def goProDownloadProgress(self, received: int, total: int) -> None:
        elapsed = max(time.monotonic() - self.goproDownloadStartedAt, 0.001)
        if total:
            rate = received / elapsed
            remaining = max(0, int((total - received) / rate)) if rate else 0
            self.goproDownloadStatusLabel.setText(
                f"正在下載：{self.goproDownloadName} — {received / total:.0%}，剩約 {remaining} 秒"
            )
        else:
            self.goproDownloadStatusLabel.setText(
                f"正在下載：{self.goproDownloadName} — {received / 1024 / 1024:.1f} MB"
            )

    def goProDownloadCompleted(self, path: object) -> None:
        video_path = Path(str(path))
        self.goproDownloadStatusLabel.setText(f"攝影機 {self.goproDownloadCameraNumber} 已下載：{video_path.name}")
        self.appendLog(f"攝影機 | 已下載影片：{video_path}")
        session = self.rideSession or self.latestRideSession
        if session is not None:
            key = "gopro" if self.goproDownloadCameraNumber == 1 else "gopro2"
            session.setdefault(key, {})["downloaded_video"] = str(video_path)
            # A collection that has already ended has had its analysis JSON
            # written. Update that metadata after a later download as well.
            if self.rideSession is None and self.collectionOutput:
                try:
                    save_session(analysisOutputPath(self.collectionOutput), session)
                except (OSError, ValueError) as exc:
                    self.appendLog(f"攝影機 | 無法將影片連結寫入分析 JSON：{exc}")

    def goProDownloadFailed(self, message: str) -> None:
        detail = message or "Unknown download error"
        self.goproDownloadStatusLabel.setText(
            "下載失敗：攝影機 Wi-Fi 無回應。請在 Windows Wi-Fi 選取相機的 GP-xxxx 網路後再試"
        )
        self.appendLog(f"攝影機 | 影片下載失敗：{detail}")

    def goProDownloadFinished(self) -> None:
        worker, self.goproDownloadWorker = self.goproDownloadWorker, None
        if worker:
            worker.deleteLater()
        self.goproDownloadButton.setEnabled(True)
        self.goproChooseVideoButton.setEnabled(True)

    def setStreaming(self, streaming: bool) -> None:
        testing = self.testWorker is not None
        self.startButton.setEnabled(not streaming and not testing)
        self.calibrateButton.setEnabled(not streaming and not testing)
        self.stopButton.setEnabled(streaming)
        self.discardButton.setEnabled(
            not self.calibrationOnly and self.currentTestDecision is None
            and (streaming or self.collectedRideSession is not None or self.pendingBaselineRecords is not None)
        )
        self.saveDatabaseButton.setEnabled(
            not streaming and self.databasePendingSave is not None
            and self.activeDatabaseConfig is not None
            and not (self.databaseWriter and self.databaseWriter.isRunning())
            and self.currentTestDecision is None
        )
        self.hostEdit.setEnabled(not streaming and not testing)
        self.testButton.setEnabled(not streaming and not testing)
        self.durationMinutesSpin.setEnabled(not streaming)
        self.durationSecondsSpin.setEnabled(not streaming)
        self.pathEdit.setEnabled(not streaming)
        self.browseButton.setEnabled(not streaming)
        self.recordingIndicator.setVisible(streaming)
        if hasattr(self, "goproTestButton"):
            self.goproTestButton.setEnabled(not streaming and not (self.goproWorker and self.goproWorker.isRunning()))
        if hasattr(self, "gopro2TestButton"):
            self.gopro2TestButton.setEnabled(not streaming and not (self.gopro2Worker and self.gopro2Worker.isRunning()))
        if hasattr(self, "goproDisconnectButton"):
            self.goproDisconnectButton.setEnabled(
                not streaming and bool(self.goproWorker and self.goproWorker.isRunning())
            )
        if hasattr(self, "gopro2DisconnectButton"):
            self.gopro2DisconnectButton.setEnabled(
                not streaming and bool(self.gopro2Worker and self.gopro2Worker.isRunning())
            )
        for check in (self.useEmgCheck, self.useTrainerCheck, self.usePedalCheck, self.useGoProCheck):
            check.setEnabled(not streaming)

    def chooseOutput(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "選擇 CSV 輸出資料夾", self.pathEdit.text())
        if directory:
            self.pathEdit.setText(directory)
            self.saveOutputDirectory()

    def saveOutputDirectory(self) -> None:
        self.settings.setValue("output/directory", self.pathEdit.text().strip())

    def testConnection(self) -> None:
        host = self.hostEdit.text().strip()
        if not host:
            QMessageBox.warning(self, "缺少位址", "請輸入 SDK Server IP 位址。")
            return
        self.setEmgStatus("正在測試連線…", "working")
        self.testWorker = ConnectionWorker(host)
        self.testWorker.connected.connect(lambda banner: self.emgStatus.setToolTip(banner))
        self.testWorker.base_ready.connect(lambda serial: self.baseLabel.setText(f"Base: {serial}"))
        self.testWorker.sensor_states_ready.connect(self.updateSensorStates)
        self.testWorker.failed.connect(self.emgConnectionFailed)
        self.testWorker.finished.connect(self.testFinished)
        self.setStreaming(False)
        self.testWorker.start()

    def testFinished(self) -> None:
        worker, self.testWorker = self.testWorker, None
        if worker:
            worker.deleteLater()
        if not self.emgStatus.text().startswith("連線失敗"):
            status = "已連線；啟用感測器已更新" if any(self.sensorActive) else "SDK 已連線；沒有啟用的 EMG 感測器"
            self.setEmgStatus(status, "connected")
            self.setEmgConnectionState(True)
        self.setStreaming(False)

    def emgConnectionFailed(self, message: str) -> None:
        self.setEmgStatus(f"連線失敗：{message}", "error")
        self.setEmgConnectionState(False)
        self.sensorStatesKnown = False
        self.sensorActive = [False] * CHANNEL_COUNT
        self.sensorSerials = {}
        self.updateSensorRows()

    def updateSensorStates(self, paired: list[int], active: list[int], serials: dict[int, str]) -> None:
        self.sensorStatesKnown = True
        self.sensorActive = [index + 1 in active for index in range(CHANNEL_COUNT)]
        self.sensorSerials = serials
        if self.rideSession is not None:
            self.rideSession["channels"] = {
                str(slot): {"mapping_name": self.mappingIdentity(slot - 1),
                            "label": self.mappings[slot - 1].chinese_name,
                            "sensor_serial": serials.get(slot, "Unknown SID")}
                for slot in active}
        self.updateSensorRows()
        for index, check in enumerate(self.sensorChecks):
            check.setChecked(self.sensorActive[index])
        if self.calibrationOnly and self.preprocessor is not None and self.calibrationSession is None:
            self.calibrationSession = CalibrationSession(self.currentSampleRate, {index for index, enabled in enumerate(self.sensorActive) if enabled})

    def beginGoProRecording(self) -> None:
        """Start 攝影機 asynchronously once the data collection is live."""
        if not self.useGoProCheck.isChecked():
            return
        self.beginSecondGoProRecording()
        if not self.goproAddress:
            return
        if self.goproRecordingStarted:
            self.appendLog("攝影機 | start skipped: app already marked the camera as recording")
            return
        if self.goproWorker and self.goproWorker.isRunning():
            if self.goproWorker.action == "connect":
                self.appendLog("攝影機 | sending start through the pre-connected Bluetooth session")
                self.goproStartConfirmed = False
                self.goproAwaitingStartConfirmation = True
                self.goproConnectionLabel.setText("● 攝影機：正在啟動錄影")
                FluentThemeManager.set_property(self.goproConnectionLabel, "fluentSeverity", "warning")
                self.goproWorker.request_start()
            else:
                self.appendLog("攝影機 | previous command is still running")
            return
        self.appendLog("攝影機 | no pre-connected session; connect and test 攝影機 first")
        self.goproStatusLabel.setText("請先按「配對並測試 攝影機」，保持連線後再開始收集。")

    def stopGoProRecording(self) -> None:
        """Request camera stop without blocking the EMG/CSV shutdown path."""
        self.stopSecondGoProRecording()
        # A start worker now owns one persistent BLE session.  Do not open a
        # competing second connection: ask that same worker to send Stop.
        if self.goproWorker and self.goproWorker.isRunning() and self.goproWorker.action == "connect":
            if not self.goproRecordingStarted and not self.goproAwaitingStartConfirmation:
                return
            if self.goproStopRequested:
                return
            self.goproStopRequested = True
            self.goproAwaitingStartConfirmation = False
            self.goproRecordingStarted = False
            self.appendLog("攝影機 | stop requested on the active Bluetooth session")
            self.goproConnectionLabel.setText("● 攝影機：正在停止錄影")
            FluentThemeManager.set_property(self.goproConnectionLabel, "fluentSeverity", "warning")
            self.goproWorker.request_stop()
            return
        if not self.goproRecordingStarted:
            return
        self.goproAwaitingStartConfirmation = False
        self.goproRecordingStarted = False
        self.appendLog("攝影機 | stopping recording…")
        self.goproConnectionLabel.setText("● 攝影機：正在停止錄影")
        FluentThemeManager.set_property(self.goproConnectionLabel, "fluentSeverity", "warning")
        worker = GoProCommandWorker("stop", self.goproAddress or None, self.goproIdentifier or None)
        self.goproWorker = worker
        worker.completed.connect(self.goProCommandCompleted)
        worker.failed.connect(lambda message: self.goProCommandFailed("stop", message))
        worker.finished.connect(self.goProCommandFinished)
        worker.start()

    def goProCommandCompleted(self, result: GoProResult) -> None:
        self.goproAddress = result.address
        self.settings.setValue("gopro/address", result.address)
        if result.wifi_ssid and result.wifi_password:
            self.goproWifiSsid = result.wifi_ssid
            self.goproWifiPassword = result.wifi_password
        timestamp = result.timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        if result.action == "start":
            self.goproRecordingStarted = True
            self.setGoProConnectionState(True, recording=True)
            if self.goproStartConfirmed:
                self.setGoProRecordingConfirmed()
        elif result.action == "stop":
            self.goproRecordingStarted = False
            self.goproAwaitingStartConfirmation = False
            self.goproStopRequested = False
            self.setGoProConnectionState(True)
        else:
            self.setGoProConnectionState(True)
        if result.action == "verify" and hasattr(self, "goproStatusLabel"):
            self.goproStatusLabel.setText(f"已連線：{result.name}（{result.address}）；未開始錄影")
            self.goproDisconnectButton.setEnabled(True)
        elif result.action == "start" and not self.goproStartConfirmed and hasattr(self, "goproStatusLabel"):
            self.goproStatusLabel.setText("錄影指令已送出；請確認 攝影機 螢幕上的紅點／計時器")
        elif result.action == "stop" and hasattr(self, "goproStatusLabel"):
            self.goproStatusLabel.setText("已連線；攝影機 已停止錄影")
        if result.action in {"start", "stop"}:
            session = self.rideSession or self.latestRideSession
            if session is not None:
                video = session.setdefault("gopro", {})
                video[f"{result.action}_timestamp"] = timestamp
                video["camera_name"] = result.name
                video["bluetooth_address"] = result.address
                for detail in result.details:
                    if detail.startswith("Camera model: "):
                        video["camera_model"] = detail.removeprefix("Camera model: ")
                    elif detail.startswith("Firmware revision: "):
                        video["firmware_revision"] = detail.removeprefix("Firmware revision: ")
                if self.rideSession is None and self.collectionOutput:
                    try:
                        save_session(analysisOutputPath(self.collectionOutput), session)
                    except (OSError, ValueError) as exc:
                        self.appendLog(f"攝影機 1 | 無法保存錄影時間：{exc}")
        self.appendLog(f"攝影機 | {result.action} 成功：{result.name}，時間 {timestamp}")
        for detail in result.details:
            self.appendLog(f"攝影機 | {detail}")

    def goProDiagnostic(self, message: str) -> None:
        """Log BLE notifications and promote successful shutter responses to UI state."""
        self.appendLog(f"攝影機 | {message}")
        # Open GoPro command response format is: length, command id, status.
        # 02 01 00 therefore confirms shutter (01) succeeded (00).
        if message.strip().endswith("02 01 00") and self.goproAwaitingStartConfirmation:
            self.goproStartConfirmed = True
            if self.goproRecordingStarted:
                self.setGoProRecordingConfirmed()

    def setGoProRecordingConfirmed(self) -> None:
        """Show a camera-confirmed recording state in the connection badge."""
        self.goproConnectionLabel.setText("● 攝影機：錄影中（已確認）")
        self.goproConnectionLabel.setToolTip("攝影機 已回覆快門指令成功，正在錄影。")
        FluentThemeManager.set_property(self.goproConnectionLabel, "fluentSeverity", "success")
        if hasattr(self, "goproStatusLabel"):
            self.goproStatusLabel.setText("攝影機 錄影中；已收到快門成功回覆")

    def goProCommandFailed(self, action: str, message: str) -> None:
        # A camera is optional: data acquisition remains valid when it is absent.
        self.goproRecordingStarted = False
        self.goproAwaitingStartConfirmation = False
        self.setGoProConnectionState(False)
        if hasattr(self, "goproDisconnectButton"):
            self.goproDisconnectButton.setEnabled(False)
        if action == "verify" and hasattr(self, "goproStatusLabel"):
            self.goproStatusLabel.setText(f"連線失敗：{message}")
        elif hasattr(self, "goproStatusLabel"):
            self.goproStatusLabel.setText(f"攝影機 {action} 失敗：{message}")
        self.appendLog(f"攝影機 | {action} 失敗，EMG 收集持續進行：{message}")

    def goProCommandFinished(self) -> None:
        worker, self.goproWorker = self.goproWorker, None
        self.goproStopRequested = False
        if worker:
            worker.deleteLater()
            if worker.action == "connect" and not self.goproRecordingStarted:
                self.setGoProConnectionState(False)
                if hasattr(self, "goproDisconnectButton"):
                    self.goproDisconnectButton.setEnabled(False)
        if hasattr(self, "goproTestButton"):
            self.goproTestButton.setEnabled(not self.streamWorker and not self.bikeOnlySession and not self.goproRecordingStarted)
        if self.goproStopPending:
            self.goproStopPending = False
            QTimer.singleShot(0, self.stopGoProRecording)

    def beginSecondGoProRecording(self) -> None:
        if not self.gopro2Address:
            return
        if self.gopro2RecordingStarted:
            return
        worker = self.gopro2Worker
        if worker and worker.isRunning() and worker.action == "connect":
            self.gopro2StartConfirmed = False
            self.gopro2AwaitingStartConfirmation = True
            self.gopro2ConnectionLabel.setText("● 攝影機 2：正在啟動錄影")
            FluentThemeManager.set_property(self.gopro2ConnectionLabel, "fluentSeverity", "warning")
            worker.request_start()
            self.appendLog("攝影機 2 | 已送出開始錄影指令")
            return
        self.gopro2StatusLabel.setText("攝影機 2 尚未配對；本次未啟動錄影")
        self.appendLog("攝影機 2 | 尚未配對，未啟動錄影")

    def stopSecondGoProRecording(self) -> None:
        worker = self.gopro2Worker
        if worker and worker.isRunning() and worker.action == "connect":
            if (not self.gopro2RecordingStarted and not self.gopro2AwaitingStartConfirmation) or self.gopro2StopRequested:
                return
            self.gopro2StopRequested = True
            self.gopro2AwaitingStartConfirmation = False
            self.gopro2RecordingStarted = False
            self.gopro2ConnectionLabel.setText("● 攝影機 2：正在停止錄影")
            FluentThemeManager.set_property(self.gopro2ConnectionLabel, "fluentSeverity", "warning")
            worker.request_stop()
            self.appendLog("攝影機 2 | 已送出停止錄影指令")
            return
        if not self.gopro2RecordingStarted:
            return
        self.gopro2RecordingStarted = False
        worker = GoProCommandWorker("stop", self.gopro2Address or None, self.gopro2Identifier or None)
        self.gopro2Worker = worker
        worker.completed.connect(self.secondGoProCommandCompleted)
        worker.failed.connect(lambda message: self.secondGoProCommandFailed("stop", message))
        worker.finished.connect(self.secondGoProCommandFinished)
        worker.start()

    def secondGoProCommandCompleted(self, result: GoProResult) -> None:
        self.gopro2Address = result.address
        self.settings.setValue("gopro2/address", result.address)
        if result.wifi_ssid and result.wifi_password:
            self.gopro2WifiSsid = result.wifi_ssid
            self.gopro2WifiPassword = result.wifi_password
        timestamp = result.timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        if result.action == "start":
            self.gopro2RecordingStarted = True
            self.setSecondGoProConnectionState(True, recording=True)
            self.gopro2StatusLabel.setText("攝影機 2 已收到錄影指令；請確認螢幕上的紅點")
            if self.gopro2StartConfirmed:
                self.setSecondGoProRecordingConfirmed()
        elif result.action == "stop":
            self.gopro2RecordingStarted = False
            self.gopro2AwaitingStartConfirmation = False
            self.gopro2StopRequested = False
            self.setSecondGoProConnectionState(True)
            self.gopro2StatusLabel.setText("攝影機 2 已停止錄影")
        else:
            self.setSecondGoProConnectionState(True)
            self.gopro2StatusLabel.setText(f"已連線：{result.name}（{result.address}）")
            self.gopro2DisconnectButton.setEnabled(True)
        if result.action in {"start", "stop"}:
            session = self.rideSession or self.latestRideSession
            if session is not None:
                video = session.setdefault("gopro2", {})
                video[f"{result.action}_timestamp"] = timestamp
                video["camera_name"] = result.name
                video["bluetooth_address"] = result.address
                for detail in result.details:
                    if detail.startswith("Camera model: "):
                        video["camera_model"] = detail.removeprefix("Camera model: ")
                    elif detail.startswith("Firmware revision: "):
                        video["firmware_revision"] = detail.removeprefix("Firmware revision: ")
                if self.rideSession is None and self.collectionOutput:
                    try:
                        save_session(analysisOutputPath(self.collectionOutput), session)
                    except (OSError, ValueError) as exc:
                        self.appendLog(f"攝影機 2 | 無法保存錄影時間：{exc}")
        self.appendLog(f"攝影機 2 | {result.action} 成功：{result.name}，時間 {timestamp}")

    def secondGoProDiagnostic(self, message: str) -> None:
        self.appendLog(f"攝影機 2 | {message}")
        if message.strip().endswith("02 01 00") and self.gopro2AwaitingStartConfirmation:
            self.gopro2StartConfirmed = True
            if self.gopro2RecordingStarted:
                self.setSecondGoProRecordingConfirmed()

    def setSecondGoProRecordingConfirmed(self) -> None:
        self.gopro2ConnectionLabel.setText("● 攝影機 2：錄影中（已確認）")
        FluentThemeManager.set_property(self.gopro2ConnectionLabel, "fluentSeverity", "success")
        self.gopro2StatusLabel.setText("攝影機 2 錄影中；已收到快門成功回覆")

    def secondGoProCommandFailed(self, action: str, message: str) -> None:
        self.gopro2RecordingStarted = False
        self.gopro2AwaitingStartConfirmation = False
        self.gopro2StopRequested = False
        self.setSecondGoProConnectionState(False)
        self.gopro2DisconnectButton.setEnabled(False)
        self.gopro2StatusLabel.setText(f"攝影機 2 {action} 失敗：{message}")
        self.appendLog(f"攝影機 2 | {action} 失敗，其他資料收集持續進行：{message}")

    def secondGoProCommandFinished(self) -> None:
        worker, self.gopro2Worker = self.gopro2Worker, None
        self.gopro2StopRequested = False
        if worker:
            worker.deleteLater()
            if worker.action == "connect" and not self.gopro2RecordingStarted:
                self.setSecondGoProConnectionState(False)
                self.gopro2DisconnectButton.setEnabled(False)
        self.gopro2TestButton.setEnabled(not self.streamWorker and not self.bikeOnlySession and not self.gopro2RecordingStarted)

    def beginTrainerRecording(self) -> None:
        self.beginCollectionDistance()
        if self.trainerOutput is None:
            self.appendLog("阻力計未連線；本次不輸出阻力計 CSV")
            return
        try:
            self.trainerRecorder = TrainerCsvRecorder(self.trainerOutput)
            self.trainerRecorder.start()
            if self.infoRecorder:
                native = (
                    f"{self.commandedNativeResistance:g}"
                    if self.commandedNativeResistance is not None else "設備未回報"
                )
                self.infoRecorder.setSettings("阻力計", [
                    f"固定阻力等級：{self.resistanceSpin.value()} / 30",
                    f"設備原生阻力：{native}",
                ])
            self.appendLog(f"阻力計 CSV 開始輸出：{self.trainerOutput.name}")
        except OSError as exc:
            self.trainerRecorder = None
            self.appendLog(f"阻力計 CSV 輸出失敗：{exc}")
            QMessageBox.warning(self, "阻力計 CSV 輸出錯誤", str(exc))

    def closeTrainerRecording(self) -> None:
        if self.trainerRecorder is None:
            self.distanceSessionActive = False
            return
        recorder, self.trainerRecorder = self.trainerRecorder, None
        try:
            elapsed = recorder.close()
        except OSError as exc:
            self.appendLog(f"阻力計 CSV 結束寫入失敗：{exc}")
            return
        self.appendLog(f"阻力計 CSV 已輸出 {recorder.rows} 筆 telemetry")
        if self.infoRecorder:
            self.infoRecorder.append("阻力計資料", [
                f"阻力計記錄筆數：{recorder.rows}",
                f"阻力計收集時間：{elapsed:.1f} 秒",
                f"本次騎乘距離：{self.collectionDistanceMeters or 0} m",
            ])
        self.distanceSessionActive = False

    def beginPedalRecording(self) -> None:
        if self.pedalOutput is None:
            self.appendLog("踏板未連線，本次不輸出踏板 CSV")
            return
        try:
            self.pedalRecorder = PedalCsvRecorder(self.pedalOutput)
            self.pedalRecorder.start()
            if self.infoRecorder:
                device = self.pedalDevices.currentText().strip() or "已連線踏板"
                self.infoRecorder.setSettings("踏板", [f"功率計裝置：{device}"])
            self.pedalSummarySource = "current"
            self.summaryRecords = []
            self.currentSessionSummaryButton.setEnabled(True)
            self.appendLog(f"踏板 CSV 開始輸出：{self.pedalOutput.name}")
        except OSError as exc:
            self.pedalRecorder = None
            self.appendLog(f"踏板 CSV 建立失敗：{exc}")
            QMessageBox.warning(self, "踏板 CSV 建立失敗", str(exc))

    def closePedalRecording(self) -> None:
        if self.pedalRecorder is None:
            return
        recorder, self.pedalRecorder = self.pedalRecorder, None
        elapsed = recorder.close()
        self.latestPedalRecords = list(recorder.records)
        summary = summarize_pedal_records(self.latestPedalRecords)
        self.showCurrentSessionSummary()
        self.appendLog(f"踏板 CSV 已完成：{recorder.rows} 筆資料")
        if recorder.records:
            try:
                fitPath = exportPedalFit(recorder.records, recorder.outputPath.with_suffix(".fit"))
                self.appendLog(f"踏板 FIT 已完成：{fitPath.name}")
            except Exception as exc:
                self.appendLog(f"踏板 FIT 輸出失敗：{exc}")
        if self.infoRecorder:
            self.infoRecorder.append("踏板資料", [
                *pedal_summary_lines(summary),
            ])

    def pedalReady(self) -> None:
        self.pedalBluetoothReady = True
        self.startInitialBluetoothScan()

    def trainerReady(self) -> None:
        self.trainerBluetoothReady = True
        self.startInitialBluetoothScan()

    # Final scan-assignment flow: scan feedback belongs in the event log, while
    # the connection panel only presents connected/disconnected state.
    def scanCyclingDevices(self) -> None:
        if self.bluetoothScanWorker and self.bluetoothScanWorker.isRunning():
            return
        self.pedalScanInProgress = True
        self.scanTrainerButton.setEnabled(False)
        self.scanPedalButton.setEnabled(False)
        self.appendLog("Bluetooth scan started")
        self.bluetoothScanWorker = CyclingDeviceScanWorker()
        self.bluetoothScanWorker.devicesFound.connect(self.showCyclingDevices)
        self.bluetoothScanWorker.failed.connect(self.cyclingScanFailed)
        self.bluetoothScanWorker.finished.connect(self.finishCyclingScan)
        self.bluetoothScanWorker.start()

    def showCyclingDevices(self, devices: list[tuple[str, str]]) -> None:
        self.showScanResults(devices)
        self.appendLog(f"Bluetooth scan | {len(devices)} devices found")

    def showScanResults(self, devices: list[tuple[str, str]]) -> None:
        if not hasattr(self, "scanResultsLayout"):
            return
        while self.scanResultsLayout.count():
            item = self.scanResultsLayout.takeAt(0)
            if widget := item.widget():
                widget.deleteLater()
        if not devices:
            self.scanResultsLayout.addWidget(QLabel("未找到藍牙裝置", objectName="muted"))
            self.scanResultsLayout.addStretch()
            return
        self.scanResultButtons: list[tuple[str, QPushButton]] = []
        for address, name in sorted(devices, key=lambda item: item[1].casefold()):
            button = QPushButton(f"{name or 'Unknown device'}  ·  {address}")
            button.setCheckable(True)
            button.setToolTip("點選此裝置，再在上方設定為阻力計、踏板或 攝影機")
            button.setFixedWidth(500)
            FluentThemeManager.set_property(button, "fluentRole", "scanResult")
            button.clicked.connect(
                lambda _checked=False, deviceAddress=address, deviceName=name: self.selectScannedDevice(
                    deviceAddress, deviceName
                )
            )
            self.scanResultsLayout.addWidget(button, 0, Qt.AlignLeft)
            self.scanResultButtons.append((address, button))
        self.scanResultsLayout.addStretch()

    def selectScannedDevice(self, address: str, name: str) -> None:
        self.selectedScannedDevice = (address, name)
        for buttonAddress, button in getattr(self, "scanResultButtons", []):
            selected = buttonAddress == address
            button.setChecked(selected)
            FluentThemeManager.set_property(button, "fluentSelected", "true" if selected else "false")
        label = f"{name or 'Unknown device'} · {address}"
        self.selectedScannedDeviceLabel.setText(label)
        self.assignTrainerButton.setEnabled(True)
        self.assignPedalButton.setEnabled(True)
        self.assignGoProButton.setEnabled(True)
        self.assignGoPro2Button.setEnabled(True)
        self.appendLog(f"Device selected | {label}")

    def assignSelectedScannedDevice(self, role: str) -> None:
        if self.selectedScannedDevice is None:
            return
        address, name = self.selectedScannedDevice
        label = f"{name or 'Unknown device'} · {address}"
        if role == "阻力計":
            self.trainerDevices.clear()
            self.trainerDevices.addItem(label, address)
            self.trainerDevices.setCurrentIndex(0)
        elif role == "踏板":
            if name.strip().upper().endswith(" R"):
                self.appendLog(f"Device assignment skipped | right pedal: {label}")
                return
            self.pedalDevices.clear()
            self.pedalDevices.addItem(label, address)
            self.pedalDevices.setCurrentIndex(0)
        elif role == "攝影機":
            if address == self.gopro2Address:
                QMessageBox.warning(self, "攝影機", "這台已設定為攝影機 2。")
                return
            if self.goproWorker and self.goproWorker.isRunning():
                QMessageBox.warning(self, "攝影機", "請先中斷攝影機 1，再更換裝置。")
                return
            self.goproAddress = address
            self.goproWifiSsid = None
            self.goproWifiPassword = None
            suffix = name.rsplit(" ", 1)[-1]
            self.goproIdentifier = suffix if suffix.isdigit() else ""
            self.settings.setValue("gopro/address", address)
            self.settings.setValue("gopro/identifier", self.goproIdentifier)
            self.setGoProConnectionState(False)
            self.goproStatusLabel.setText(f"已選擇：{label}；可按「測試攝影機連線」")
        elif role == "攝影機 2":
            if address == self.goproAddress:
                QMessageBox.warning(self, "攝影機 2", "這台已設定為攝影機 1。")
                return
            if self.gopro2Worker and self.gopro2Worker.isRunning():
                QMessageBox.warning(self, "攝影機 2", "請先中斷攝影機 2，再更換裝置。")
                return
            self.gopro2Address = address
            self.gopro2WifiSsid = None
            self.gopro2WifiPassword = None
            suffix = name.rsplit(" ", 1)[-1]
            self.gopro2Identifier = suffix if suffix.isdigit() else ""
            self.settings.setValue("gopro2/address", address)
            self.settings.setValue("gopro2/identifier", self.gopro2Identifier)
            self.setSecondGoProConnectionState(False)
            self.gopro2StatusLabel.setText(f"已選擇：{label}；可按「配對並測試攝影機 2」")
        self.appendLog(f"Device assignment | {role}: {label}")
