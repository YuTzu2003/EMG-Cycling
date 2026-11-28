from __future__ import annotations

from .components import (
    COLORS,
    FluentThemeManager,
    QApplication,
    QColor,
    QGraphicsProxyWidget,
    QStyle,
    QToolButton,
    Qt,
    np,
    pg,
)


class PlotUiMixin:

    @staticmethod
    def lockAnalysisPlots(*plots) -> None:
        """Keep report charts readable; body-map zoom remains intentionally separate."""
        for plot in plots:
            item = plot.getPlotItem() if hasattr(plot, "getPlotItem") else plot
            item.setMouseEnabled(x=False, y=False)
            item.setMenuEnabled(False)

    def applySummaryPlotTheme(self, *_args) -> None:
        tokens = FluentThemeManager.DARK if QApplication.instance().styleHints().colorScheme().name == "Dark" else FluentThemeManager.LIGHT
        for widget in (self.summaryPlots, self.ridePlots, self.angleCurvePlot,
                       self.angleHeatPlot, self.anglePhasePlot, self.angleReportRmsPlot,
                       self.angleReportMdfPlot, self.angleReportProfiles,
                       self.angleReportCycleLeftPlot, self.angleReportCycleRightPlot,
                       *self.angleReportFatigueTrendPlots):
            widget.setBackground(tokens["surface_background"])
        for plot in (self.powerAnalysisPlot, self.cadenceAnalysisPlot, self.balanceAnalysisPlot,
                     self.rmsAverageBarPlot, self.rmsPeakBarPlot, self.emgEnvelopePlot,
                     self.angleCurvePlot.getPlotItem(),
                     self.angleHeatPlot.getPlotItem(), self.anglePhasePlot.getPlotItem(),
                     self.angleReportRmsPlot.getPlotItem(), self.angleReportMdfPlot.getPlotItem(),
                     self.angleReportCycleLeftPlot.getPlotItem(), self.angleReportCycleRightPlot.getPlotItem(),
                     *(plot.getPlotItem() for plot in self.angleReportFatigueTrendPlots)):
            for axis_name in ("left", "bottom"):
                axis = plot.getAxis(axis_name)
                axis.setPen(tokens["text_secondary"])
                axis.setTextPen(tokens["text_primary"])
        for plot in getattr(self, "databaseComparisonPlots", []):
            plot.setBackground("#ffffff")
            for axis_name in ("left", "bottom"):
                axis = plot.getAxis(axis_name)
                axis.setPen("#667085")
                axis.setTextPen("#1f2937")
            plot.getPlotItem().titleLabel.setAttr("color", "#1f2937")
        if hasattr(self, "plotWidget"):
            self.plotWidget.setBackground(tokens["surface_background"])
            for plot, _curve, stats in self.curves.values():
                stats.setColor(tokens["text_secondary"])
                for axis_name in ("left", "bottom"):
                    axis = plot.getAxis(axis_name)
                    axis.setPen(tokens["text_secondary"])
                    axis.setTextPen(tokens["text_primary"])
        if hasattr(self, "leftPowerBalanceRing"):
            self.leftPowerBalanceRing.setThemeColors(tokens["success"], tokens["border_primary"], tokens["text_primary"],)
            self.rightPowerBalanceRing.setThemeColors(tokens["brand_background"], tokens["border_primary"], tokens["text_primary"],)

    def onSystemThemeChanged(self, *_args) -> None:
        FluentThemeManager(QApplication.instance()).apply()
        self.applySummaryPlotTheme()

    def attachPlotFitButton(self, plot: pg.PlotItem, chart_name: str, callback=None) -> QToolButton:
        """Place an independent auto-fit control inside a plot's title row."""
        button = QToolButton()
        button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_TitleBarMaxButton))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setToolTip(f"自動縮放：{chart_name}")
        button.setAccessibleName(f"自動縮放 {chart_name}")

        def fit_plot() -> None:
            plot.enableAutoRange(x=True, y=True)
            plot.autoRange()

        button.clicked.connect(callback or fit_plot)
        proxy = QGraphicsProxyWidget()
        proxy.setWidget(button)
        # PlotItem's first layout row is outside the data ViewBox, so the
        # icon remains at the upper right while panning or zooming data.
        plot.layout.addItem(proxy, 0, 2)
        return button

    def resetLivePlotView(self) -> None:
        self.refreshPlots()

    def rebuildPlots(self) -> None:
        if not hasattr(self, "plotWidget"):
            return
        selected = [
            index for index, check in enumerate(self.sensorChecks)
            if check.isChecked() and self.sensorActive[index]
        ]
        self.plotWidget.clear()
        self.curves.clear()
        if not selected:
            # Keep the coordinate system visible before EMG sensors have been
            # connected or selected, so the live-waveform area is not blank.
            plot = self.plotWidget.addPlot(row=0, col=0)
            plot.setLabel("left", "Amplitude", units="mV")
            plot.setLabel("bottom", "Time", units="s")
            plot.showGrid(x=True, y=True, alpha=0.16)
            plot.setXRange(-10, 0, padding=0)
            plot.setYRange(-1, 1, padding=0)
            plot.setMenuEnabled(False)
            self.attachPlotFitButton(plot, "即時 EMG 波形", self.resetLivePlotView)
            return
        for row, channel in enumerate(selected):
            mapping = self.mappings[channel]
            plot = self.plotWidget.addPlot(row=row, col=0)
            plot.setLabel("left", mapping.abbreviation or f"S{channel + 1:02d}", units="mV")
            if row == len(selected) - 1:
                plot.setLabel("bottom", "時間", units="s")
            else:
                plot.hideAxis("bottom")
            plot.showGrid(x=True, y=True, alpha=0.16)
            plot.setMenuEnabled(False)
            self.attachPlotFitButton(plot, f"{mapping.abbreviation or f'S{channel + 1:02d}'} EMG 波形", self.resetLivePlotView)
            color = QColor(COLORS[channel % len(COLORS)])
            fill = QColor(color)
            fill.setAlpha(56)
            curve = plot.plot(
                pen=pg.mkPen(color, width=1), fillLevel=0, brush=pg.mkBrush(fill),
            )
            curve.setDownsampling(auto=True, method="peak")
            curve.setClipToView(True)
            tokens = FluentThemeManager.DARK if QApplication.instance().styleHints().colorScheme().name == "Dark" else FluentThemeManager.LIGHT
            stats = pg.TextItem(color=tokens["text_secondary"], anchor=(1, 1))
            stats.setZValue(10)
            plot.addItem(stats)
            self.curves[channel] = (plot, curve, stats)
        self.refreshPlots()

    def refreshPlots(self) -> None:
        if not hasattr(self, "plotWidget"):
            return
        duration, count = 10, int(10 * self.currentSampleRate)
        for channel, (plot, curve, stats) in self.curves.items():
            values = np.asarray(list(self.histories[channel])[-count:], dtype=np.float32) * 1000
            xAxis = (np.arange(len(values)) - len(values) + 1) / self.currentSampleRate
            limit = 1.0
            if len(values):
                limit = max(0.05, min(20, float(np.percentile(np.abs(values), 99.5)) * 1.25))
            plot.setXRange(-duration, 0, padding=0)
            plot.setYRange(-limit, limit, padding=0)
            curve.setData(xAxis, values)
            if len(values):
                amplitudes = np.abs(values)
                mean_amplitude = float(np.mean(amplitudes))
                max_amplitude = float(np.max(amplitudes))
                stats.setText(f"平均絕對振幅：{mean_amplitude:.3f} mV\n最大絕對振幅：{max_amplitude:.3f} mV")
                stats.setPos(-0.15, limit * 0.94)
            else:
                stats.setText("等待 EMG 樣本")
                stats.setPos(-0.15, limit * 0.94)
