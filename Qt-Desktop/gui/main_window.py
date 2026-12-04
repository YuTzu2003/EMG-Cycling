from __future__ import annotations
from pathlib import Path
import sys

from PySide6.QtGui import QIcon

from .components import (
    AngleAnalysisWorker,
    AngleExportWorker,
    BaselineManager,
    BaselineRecord,
    CHANNEL_COUNT,
    CalibrationSession,
    CollectionInfoRecorder,
    ConnectionWorker,
    CyclingDeviceScanWorker,
    UploadConfig,
    UploadWriter,
    EMGAnalysisImportWorker,
    EMGPreprocessor,
    FilterSettings,
    FluentThemeManager,
    GoProCommandWorker,
    GoProDownloadWorker,
    GoProMediaListWorker,
    GoProWifiConnectWorker,
    MAPPING_PATH,
    PedalCsvRecorder,
    PedalWorker,
    QApplication,
    QFrame,
    QLabel,
    QMainWindow,
    QSettings,
    QTimer,
    RMSFeatureExtractor,
    SAMPLE_RATE,
    SecondAggregator,
    SensorLegendToggle,
    StreamWorker,
    SubjectInfo,
    TrainerCsvRecorder,
    TrainerWorker,
    baselineSettingsPath,
    datetime,
    deque,
    loadMappings,
    pg,
)
from .layout import SetupUiMixin
from .plots import PlotUiMixin
from .database import DatabaseMixin
from .devices import DevicesMixin
from .emg import EmgMixin
from .analysis import AnalysisMixin
from .session import SessionMixin


APP_ICON_PATH = Path(__file__).resolve().parents[1] / "assets" / "brand" / "emg-cycling.ico"
WINDOWS_APP_USER_MODEL_ID = "tw.edu.emgcycling.monitor"


class EmgCyclingWindow(SetupUiMixin, PlotUiMixin, DatabaseMixin, DevicesMixin, EmgMixin, AnalysisMixin, SessionMixin, QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("復健騎乘肌電分析")
        self.setWindowIcon(QIcon(str(APP_ICON_PATH)))
        self.resize(1500, 920)
        self.streamWorker: StreamWorker | None = None
        self.testWorker: ConnectionWorker | None = None
        self.emgTested = False
        self.trainerWorker = TrainerWorker()
        self.trainerIsConnected = False
        self.pedalWorker = PedalWorker()
        self.pedalIsConnected = False
        self.bluetoothScanWorker: CyclingDeviceScanWorker | None = None
        self.trainerBluetoothReady = False
        self.pedalBluetoothReady = False
        self.initialBluetoothScanStarted = False
        self.selectedScannedDevice: tuple[str, str] | None = None
        self.settings = QSettings("Delsys", "EMG Cycling Monitor")
        self.goproWorker: GoProCommandWorker | None = None
        self.gopro2Worker: GoProCommandWorker | None = None
        self.goproDownloadWorker: GoProDownloadWorker | None = None
        self.goproMediaListWorker: GoProMediaListWorker | None = None
        self.goproWifiWorker: GoProWifiConnectWorker | None = None
        self.goproWifiSsid: str | None = None
        self.goproWifiPassword: str | None = None
        self.goproWifiNextAction: str | None = None
        self.goproDownloadStartedAt = 0.0
        self.goproDownloadName = "影片"
        self.goproDownloadCameraNumber = 1
        self.goproAddress = str(self.settings.value("gopro/address", ""))
        self.goproIdentifier = str(self.settings.value("gopro/identifier", ""))
        self.gopro2Address = str(self.settings.value("gopro2/address", ""))
        self.gopro2Identifier = str(self.settings.value("gopro2/identifier", ""))
        self.gopro2WifiSsid: str | None = None
        self.gopro2WifiPassword: str | None = None
        self.gopro2IsConnected = False
        self.gopro2RecordingStarted = False
        self.gopro2StartConfirmed = False
        self.gopro2AwaitingStartConfirmation = False
        self.gopro2StopRequested = False
        # BLE commands are short-lived; this records the latest verified
        # camera-control state rather than a permanently open OS connection.
        self.goproIsConnected = False
        self.goproRecordingStarted = False
        # The camera acknowledgement and command-completed signal can arrive
        # in either order, so retain the acknowledgement independently.
        self.goproStartConfirmed = False
        self.goproAwaitingStartConfirmation = False
        self.goproStopPending = False
        self.goproStopRequested = False
        self.savedPedalAddress = str(self.settings.value("pedal/address", ""))
        self.pedalScanInProgress = False
        self.histories = [deque(maxlen=int(SAMPLE_RATE * 20)) for _ in range(CHANNEL_COUNT)]
        self.mappings = loadMappings(MAPPING_PATH)
        self.sensorChecks: list[SensorLegendToggle] = []
        self.sensorIcons: list[QLabel] = []
        self.sensorRows: list[QFrame] = []
        self.sensorActive = [False] * CHANNEL_COUNT
        self.sensorStatesKnown = False
        self.sensorSerials: dict[int, str] = {}
        self.curves: dict[int, tuple[pg.PlotItem, pg.PlotDataItem, pg.TextItem]] = {}
        self.collectionSummary: tuple[int, float, float] | None = None
        self.collectionError: str | None = None
        self.collectionStoppedEarly = False
        self.collectionOutput: Path | None = None
        self.collectionSubject = SubjectInfo()
        self.infoRecorder: CollectionInfoRecorder | None = None
        self.infoOutput: Path | None = None
        self.trainerRecorder: TrainerCsvRecorder | None = None
        self.trainerOutput: Path | None = None
        self.pedalRecorder: PedalCsvRecorder | None = None
        self.pedalOutput: Path | None = None
        self.latestPedalRecords: list[dict] = []
        self.summaryRecords: list[dict] = []
        self.pedalSummarySource = "current"
        self.rideSession: dict | None = None
        self.latestRideSession: dict | None = None
        self.collectedRideSession: dict | None = None
        self.referenceRideSession: dict | None = None
        self.rideStartedAt = 0.0
        self.lastEmgAnalysisAt = 0.0
        self.databaseWriter: UploadWriter | None = None
        self.databaseWriters: set[UploadWriter] = set()
        self.patientListWorker: UploadWriter | None = None
        self.databaseAggregator: SecondAggregator | None = None
        self.databaseStartPayload: dict | None = None
        self.databaseBufferedRows: dict[str, list[dict]] = {"emg": [], "pedal": [], "trainer": []}
        self.databasePendingSave: tuple[dict, dict[str, list[dict]], dict] | None = None
        self.pendingBaselineRecords: dict[int, BaselineRecord] | None = None
        self.previousBaselineRecords: dict[int, BaselineRecord] | None = None
        self.currentTestDecision: str | None = None
        self.decisionBeforeCalibration: str | None = None
        self.countdownStartedAt: float | None = None
        self.countdownStoppedAt: float | None = None
        self.countdownDeadline: float | None = None
        self.databaseTestId: str | None = None
        self.databaseLastTestId: str | None = None
        self.databaseComparePendingPatient: str | None = None
        self.databaseComparePendingTestId: str | None = None
        self.databaseDiscardAfterWriter: dict[UploadWriter, str] = {}
        self.databaseStartedAt: datetime | None = None
        self.activeDatabaseConfig: UploadConfig | None = None
        self.discardCurrentCollection = False
        self.bikeOnlySession = False
        self.commandedNativeResistance: float | None = None
        self.currentSampleRate = SAMPLE_RATE
        # A calibration belongs to the current patient and measurement session.
        # Keep thresholds/settings, but never restore a previous patient's RMS.
        self.baselineManager = BaselineManager(
            baselineSettingsPath(), restore_records=False, persist_records=False,
        )
        self.baselineManager.thresholds_enabled = True
        self.filterSettings = FilterSettings()
        self.preprocessor: EMGPreprocessor | None = None
        self.rmsExtractor: RMSFeatureExtractor | None = None
        self.emgAnalysisImportWorker: EMGAnalysisImportWorker | None = None
        self.angleAnalysisWorker: AngleAnalysisWorker | None = None
        self.angleExportWorker: AngleExportWorker | None = None
        self.angleAnalysisResult: dict | None = None
        self.angleEmgPath: Path | None = None
        self.anglePedalPath: Path | None = None
        self.pendingAutoAngleAnalysis = False
        self.calibrationSession: CalibrationSession | None = None
        self.calibrationOnly = False
        self.calibrationRecording = False
        # Per-slot live comparison state drives the body-map research cue.
        self.muscleStatuses: dict[int, str] = {}
        self.baselineMetricLabels: list[QLabel] = []
        self.baselineStatusLabels: list[QLabel] = []
        self.lastTrainerDistanceMeters: int | None = None
        self.collectionDistanceBaselineMeters: int | None = None
        self.collectionDistanceMeters: int | None = None
        self.collectionLastTrainerDistanceMeters: int | None = None
        self.collectionDistanceUpdatedAt: float | None = None
        self.lastDistanceRejectAt = 0.0
        self.distanceSessionActive = False
        self.buildUi()
        if hasattr(QApplication.instance().styleHints(), "colorSchemeChanged"):
            QApplication.instance().styleHints().colorSchemeChanged.connect(self.onSystemThemeChanged)
        self.applySummaryPlotTheme()
        self.connectTrainerSignals()
        self.trainerWorker.start()
        self.connectPedalSignals()
        self.pedalWorker.start()
        self.connectionStateTimer = QTimer(self)
        self.connectionStateTimer.setInterval(500)
        self.connectionStateTimer.timeout.connect(self.refreshConnectionStates)
        self.connectionStateTimer.start()
        self.analysisTimer = QTimer(self)
        self.analysisTimer.setInterval(1000)
        self.analysisTimer.timeout.connect(self.refreshLiveRideSummary)
        self.analysisTimer.start()
        self.setStreaming(False)
        self.setEmgStatus("尚未連線", "idle")
        self.setTrainerConnectionState(False)
        self.setPedalConnectionState(False)
        self.setGoProConnectionState(False)
        self.setSecondGoProConnectionState(False)
        self.setEmgConnectionState(False)
        self.setDatabaseConnectionState(False)

    def applyStyles(self) -> None:
        FluentThemeManager(QApplication.instance()).apply()


def main() -> int:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_USER_MODEL_ID)
        except (AttributeError, OSError):
            pass

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(APP_ICON_PATH)))
    window = EmgCyclingWindow()
    window.show()
    return app.exec()

if __name__ == "__main__":
    raise SystemExit(main())
