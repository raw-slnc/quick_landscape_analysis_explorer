# -*- coding: utf-8 -*-

import configparser
import datetime
import json
import math
import html
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
import zipfile

from qgis.PyQt import sip
from qgis.PyQt.QtXml import QDomDocument
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QDir,
    QEvent,
    QEventLoop,
    QLineF,
    QProcess,
    QRect,
    QRectF,
    QSize,
    QTimer,
    QUrl,
    Qt,
    pyqtSignal,
)
from qgis.PyQt.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QStandardItem,
    QStandardItemModel,
)
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QApplication,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QShortcut,
    QStyle,
    QStyleOptionComboBox,
    QStylePainter,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsColorRampShader,
    QgsCoordinateTransform,
    QgsCsException,
    QgsDistanceArea,
    QgsFeatureRequest,
    QgsGeometry,
    QgsLayerTreeGroup,
    QgsMapLayer,
    QgsMessageLog,
    QgsCoordinateReferenceSystem,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsRasterShader,
    QgsRectangle,
    QgsSettings,
    QgsTask,
    QgsSingleBandGrayRenderer,
    QgsSingleBandPseudoColorRenderer,
    QgsUnitTypes,
)
from qgis.gui import (
    QgsMapCanvas,
    QgsMapTool,
    QgsMapToolIdentify,
    QgsMapToolPan,
    QgsRubberBand,
    QgsScaleComboBox,
    QgsVertexMarker,
)

# bbox84 under its own name: methods here have local variables called bbox84.
from .conversion_dialog import ConversionDialog, bbox84 as _bbox84
from .analyses.terrain import (
    DISK_FULL_ERROR,
    NAGANO_SERVICE_ERROR,
    NO_KEPT_TILES_ERROR,
    WATERSHED_WIDEN,
    TerrainJobWorker,
    _a_series_envelope,
)
from .advanced_dialog import AdvancedSettingsDialog
from .coverage_view import REGION_KEYS, CoverageView, country_by_outline
from .mesh_overlay import MeshOverlay, region_outline
from .core import dem_store, memory, packages
from .geopdf_task import GeoPdfTask
from .maps4qgis_server import get_server
from .memory_meter import add_to_heading as _add_memory_meter
from .i18n import ENGLISH, JAPANESE, is_japanese, set_language, tr
from .ui_fonts import (
    PLUGIN_SIZE_RULE,
    ask_int,
    ask_text,
    plugin_font,
    use_plugin_font,
)
from .layer_combo import (
    LayerTreeOrderComboBox,
    LayerVisibilityButton,
    add_layer_choice,
    align_layer_choice_labels,
)
from .preview_scale import ScaleLimitSuspender
from . import focus_order, preview_tiles
from .core import session
from .management_panel import (
    EXCLUDES_PROPERTY,
    ORTHOPHOTO_PROPERTY,
    OUTPUT_KEY_PROPERTY,
    REGIONAL_DATA_PROPERTY,
    REGIONAL_GROUP_PROPERTY,
    AnalysisManagementPanel,
)
from .order_arrows import LayerOrderArrows
from .plugin import PLUGIN_NAME
from .core.crs import gdal_wkt
from .terrain import (
    coverage,
    dem_sources,
    kept_tiles,
    local_convert,
    sources,
    remote_dem,
    result_writer,
    watershed,
    world_country,
)
from .terrain.styles import SLOPE_COLORS

_LOCAL_DEM_EXTENSIONS = (
    ".tif", ".tiff", ".img", ".asc", ".vrt", ".bil", ".dem",
    ".dxf", ".dwg",
)


def _remove_temporary_file(path):
    if path:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            pass


class _PackageGeoPdfTask(QgsTask):
    ('Prepare a GeoPDF ZIP off the UI thread for a safe swap on the UI '
     'thread.')

    def __init__(self, package_path, pdf_path, crs_wkt, bounds):
        super().__init__("Maps4QGIS package")
        self.package_path = package_path
        self.pdf_path = pdf_path
        self.crs_wkt = crs_wkt
        self.bounds = bounds
        self.errorMessage = ""
        self.folderDemWarning = ""
        self.stagedPackage = None
        self.stagedFolderDem = None
        self.folderDemDestination = None

    def run(self):
        try:
            dem_replacement = None
            manifest = packages.read_manifest(self.package_path)
            dem_member = (manifest.get("outputs") or {}).get("dem_geopdf")
            with tempfile.TemporaryDirectory(
                prefix="qlae_maps4qgis_"
            ) as temporary:
                if dem_member:
                    dem_path = os.path.join(temporary, "dem_for_geopdf.tif")
                    with zipfile.ZipFile(self.package_path) as archive:
                        with (
                            archive.open(dem_member) as source,
                            open(dem_path, "wb") as target,
                        ):
                            shutil.copyfileobj(source, target, 1024 * 1024)
                    if not result_writer.covers(
                        dem_path, self.crs_wkt, self.bounds
                    ):
                        dem_replacement = os.path.join(
                            temporary, "fitted_dem.tif"
                        )
                        result_writer.save_geopdf_dem(
                            dem_path,
                            dem_replacement,
                            self.crs_wkt,
                            bounds=self.bounds,
                        )
                _manifest, self.stagedPackage = packages.stage_geopdf(
                    self.package_path,
                    self.pdf_path,
                    dem_path=dem_replacement,
                )
                # If Layers export already placed a DEM beside the PDF, keep
                # that copy in step with the ZIP's DEM after a CRS change.
                if dem_member:
                    folder_dem = os.path.join(
                        os.path.dirname(self.pdf_path), "dem_for_geopdf.tif"
                    )
                    if os.path.isfile(folder_dem):
                        staged = folder_dem + ".{}.tmp".format(
                            uuid.uuid4().hex
                        )
                        try:
                            shutil.copyfile(
                                dem_replacement or dem_path, staged
                            )
                            self.stagedFolderDem = staged
                            self.folderDemDestination = folder_dem
                        except OSError as error:
                            self.folderDemWarning = str(error)
                            _remove_temporary_file(staged)
            return True
        except (
            OSError,
            ValueError,
            RuntimeError,
            zipfile.BadZipFile,
            packages.PackageError,
        ) as error:
            self.errorMessage = str(error)
            # The manifest was read first, so a ZIP that then fails to open
            # was most likely being written by something else meanwhile.
            if isinstance(error, zipfile.BadZipFile):
                self.errorMessage += tr(
                    " The analysis ZIP may have been changed while this "
                    "ran (by a sync app or another operation). Please try "
                    "again.",
                    "（処理中に、同期ソフトや別の操作で解析ZIPが書き換えられた"
                    "可能性があります。もう一度お試しください。）",
                )
            for staged in (self.stagedPackage, self.stagedFolderDem):
                _remove_temporary_file(staged)
            return False


class PreviewAnalysisGuide(QWidget):
    """Screen-fixed guide on the preview, which is the paper of the output.

    "frame" (map-extent area): the central three-fifths, for fitting the
    subject and its surroundings. "quarters" (polygon area): lines through
    the middle, cutting the sheet into four, for the balance of the polygon
    on the sheet (where its centre lies against the sheet's centre).
    """

    FRAME = "frame"
    QUARTERS = "quarters"
    _FRAME_FRACTION = 3.0 / 5.0
    _LINE_WIDTH_POINTS = 0.3
    _UNDERLAY_WIDTH_POINTS = 0.7
    _UNDERLAY_COLOR = QColor(255, 255, 255)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._kind = self.FRAME
        self.hide()

    def setKind(self, kind):
        if kind != self._kind:
            self._kind = kind
            self.update()

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dpi = (self.logicalDpiX() + self.logicalDpiY()) / 2.0
        line_width = self._LINE_WIDTH_POINTS * dpi / 72.0
        underlay_width = self._UNDERLAY_WIDTH_POINTS * dpi / 72.0
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if self._kind == self.QUARTERS:
            middle_x = self.width() / 2.0
            middle_y = self.height() / 2.0
            lines = (
                QLineF(middle_x, 0.0, middle_x, float(self.height())),
                QLineF(0.0, middle_y, float(self.width()), middle_y),
            )
            for color, width in (
                (self._UNDERLAY_COLOR, underlay_width),
                (QColor(49, 49, 126), line_width),
            ):
                pen = QPen(color)
                pen.setWidthF(width)
                pen.setCosmetic(True)
                painter.setPen(pen)
                for line in lines:
                    painter.drawLine(line)
            return

        frame_width = self.width() * self._FRAME_FRACTION
        frame_height = self.height() * self._FRAME_FRACTION
        half_line = line_width / 2.0
        frame = QRectF(
            (self.width() - frame_width) / 2.0 + half_line,
            (self.height() - frame_height) / 2.0 + half_line,
            max(0.0, frame_width - line_width),
            max(0.0, frame_height - line_width),
        )

        # White underlay first, then the bluish grey line on top of it so the
        # frame stays visible over dark or busy backgrounds.
        underlay_pen = QPen(self._UNDERLAY_COLOR)
        underlay_pen.setWidthF(underlay_width)
        underlay_pen.setCosmetic(True)
        underlay_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(underlay_pen)
        painter.drawRect(frame)

        pen = QPen(QColor(49, 49, 126))
        pen.setWidthF(line_width)
        pen.setCosmetic(True)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.drawRect(frame)


class ASeriesPortraitPreview(QWidget):
    """An A-series map area whose portrait/landscape ratio can be switched."""

    canvasResizeStarted = pyqtSignal(object)
    canvasResized = pyqtSignal()
    _PORTRAIT_RATIO = 1.0 / math.sqrt(2.0)
    _LANDSCAPE_RATIO = math.sqrt(2.0)
    _MIN_WIDTH = 220
    _MIN_HEIGHT = 300

    def __init__(self, parent=None):
        super().__init__(parent)
        self._landscape = False
        self.setMinimumSize(self._MIN_WIDTH, self._MIN_HEIGHT)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.canvas = QgsMapCanvas(self)
        self.canvas.setCanvasColor(QColor("#ffffff"))
        self.canvas.enableAntiAliasing(True)
        self.canvas.setCachingEnabled(True)
        self.canvas.setParallelRenderingEnabled(True)
        self.canvas.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.canvas.setStyleSheet("border: 1px solid #777777;")
        # Apply this after the style sheet, which otherwise resets the
        # QGraphicsView viewport's background-fill property.
        self.canvas.viewport().setAutoFillBackground(True)
        self.analysisGuide = PreviewAnalysisGuide(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_canvas()

    def aspectRatio(self):
        return (
            self._LANDSCAPE_RATIO if self._landscape else self._PORTRAIT_RATIO
        )

    def isLandscape(self):
        return self._landscape

    def setLandscape(self, landscape):
        landscape = bool(landscape)
        if self._landscape == landscape:
            return
        self._landscape = landscape
        self._fit_canvas()

    def _fit_canvas(self):
        extent = QgsRectangle(self.canvas.extent())
        available_width = self.width()
        available_height = self.height()
        ratio = self.aspectRatio()
        target_width = min(
            available_width,
            int(round(available_height * ratio)),
        )
        target_height = int(round(target_width / ratio))
        if target_height > available_height:
            target_height = available_height
            target_width = int(round(target_height * ratio))
        target_geometry = QRect(
            (available_width - target_width) // 2,
            # When an intermediate window width temporarily constrains the A
            # frame, keep the map and its controls stacked at the top. Any
            # unavoidable spare space belongs below, never above and below.
            0,
            target_width,
            target_height,
        )
        if self.canvas.geometry() != target_geometry:
            self.canvasResizeStarted.emit(extent)
            self.canvas.setGeometry(target_geometry)
            self.canvasResized.emit()
        self.analysisGuide.setGeometry(target_geometry)
        self.analysisGuide.raise_()

    def setAnalysisGuideVisible(self, visible, kind=None):
        if kind is not None:
            self.analysisGuide.setKind(kind)
        self.analysisGuide.setVisible(bool(visible))
        if visible:
            self.analysisGuide.raise_()


class StickyToolTipButton(QToolButton):
    """A tool button whose tooltip stays while the mouse is on it.

    Qt hides a tooltip after a while and when the button is pressed. This
    one shows it at once, for a long time, limited to the button's area (Qt
    hides it when the mouse leaves), and again after a click, so a tooltip
    that changes with each click is seen changing.
    """

    _SHOW_MS = 10 * 60 * 1000

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            self.showStickyToolTip()
            return True
        return super().event(event)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.showStickyToolTip()

    def showStickyToolTip(self):
        if self.underMouse() and self.toolTip():
            QToolTip.showText(
                QCursor.pos(), self.toolTip(), self, self.rect(), self._SHOW_MS
            )


class DpiComboBox(QComboBox):
    """Resolution choices, with "Custom..." at the bottom to type one in.

    The list holds the fixed choices, the processing guide of the current
    paper (``setGuide``, marked with "*") and a typed-in value, in order. A
    typed-in value leaves the list once another one is chosen. dpiChosen is
    emitted for the user's choices only (for storing them).
    """

    dpiChosen = pyqtSignal(int)

    def __init__(self, choices, default, parent=None):
        super().__init__(parent)
        self._choices = tuple(choices)
        self._default = default
        self._guide = None
        self._lastIndex = 0
        self._fill([], default)
        self.activated.connect(self._activated)

    def _label(self, dpi):
        text = "{} dpi".format(dpi)
        if dpi == self._guide:
            text += "*"
        if dpi == self._default:
            text += tr(" (QLAE default)", " （QLAE既定値）")
        return text

    def _fill(self, extra, current):
        """Rebuild the list: the choices, the guide and ``extra``, in order."""

        before = self.dpi() if self.count() else None
        values = sorted(
            set(self._choices) | {v for v in [self._guide] + list(extra) if v}
        )
        self.blockSignals(True)
        self.clear()
        for value in values:
            self.addItem(self._label(value), value)
        self.addItem(tr("Custom...", "自由設定…"), None)
        index = self.findData(current)
        self._lastIndex = index if index >= 0 else 0
        self.setCurrentIndex(self._lastIndex)
        self.blockSignals(False)
        if self.dpi() != before:
            # Only a change of the value is news (the list is rebuilt often).
            self.currentIndexChanged.emit(self._lastIndex)

    def dpi(self):
        value = self.currentData()
        if isinstance(value, int):
            return value
        # "Custom..." is current only while its dialog is open.
        return self.itemData(self._lastIndex)

    def setGuide(self, guide):
        """The processing guide of the paper: the finest resolution that is
        exported without the size warning (marked with "*")."""

        guide = int(guide) if guide else None
        if guide == self._guide:
            return
        current = self.dpi()
        self._guide = guide
        # The current value stays even when it was the earlier guide.
        self._fill([current], current)

    def setDpi(self, dpi):
        dpi = int(dpi)
        if not CUSTOM_DPI_RANGE[0] <= dpi <= CUSTOM_DPI_RANGE[1]:
            return
        self._fill([dpi], dpi)

    def _activated(self, index):
        if self.itemData(index) is not None:
            value = self.itemData(index)
            # A typed-in value leaves the list once another one is chosen.
            self._fill([value], value)
            self.dpiChosen.emit(value)
            return
        value, ok = ask_int(
            self,
            tr("Resolution", "解像度"),
            tr("Resolution (dpi):", "解像度（dpi）："),
            self.itemData(self._lastIndex),
            CUSTOM_DPI_RANGE[0],
            CUSTOM_DPI_RANGE[1],
        )
        if ok:
            self.setDpi(value)
            self.dpiChosen.emit(value)
        else:
            self.setCurrentIndex(self._lastIndex)


class GroupedSourceComboBox(QComboBox):
    """Combo whose list items are indented under group headers.

    The indent only helps in the open list; the closed combo shows the
    chosen item without it.
    """

    popupAboutToShow = pyqtSignal()

    def showPopup(self):
        # Lets the list be brought up to date (which sources can be used).
        self.popupAboutToShow.emit()
        super().showPopup()

    def paintEvent(self, event):
        del event
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = option.currentText.strip()
        if self.currentIndex() < 0:
            # This paintEvent replaces QComboBox's, which draws the
            # placeholder.
            option.currentText = self.placeholderText()
            option.palette.setColor(
                QPalette.ColorRole.ButtonText,
                self.palette().color(QPalette.ColorRole.PlaceholderText),
            )
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


class LocalDemComboBox(QComboBox):
    """Keep the extension visible when the chosen filename is too long."""

    def paintEvent(self, event):
        del event
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        if self.currentIndex() < 0:
            option.currentText = self.placeholderText()
            option.palette.setColor(
                QPalette.ColorRole.ButtonText,
                self.palette().color(QPalette.ColorRole.PlaceholderText),
            )
        else:
            name, extension = os.path.splitext(option.currentText)
            edit_rect = self.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox,
                option,
                QStyle.SubControl.SC_ComboBoxEditField,
                self,
            )
            available = max(0, edit_rect.width() - 4)
            stem_width = max(
                0, available - self.fontMetrics().horizontalAdvance(extension)
            )
            option.currentText = (
                self.fontMetrics().elidedText(
                    name, Qt.TextElideMode.ElideRight, stem_width
                ) + extension
            )
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


class PreviewPolygonSelectionTool(QgsMapToolIdentify):
    """QGIS-style click and rectangle selection for the preview canvas."""

    selectionRequested = pyqtSignal(object, object)

    def __init__(self, canvas):
        super().__init__(canvas)
        self._layer = None
        self._pressPosition = None
        self._dragging = False
        self._selectionRubber = QgsRubberBand(
            canvas, Qgis.GeometryType.Polygon
        )
        self._selectionRubber.setStrokeColor(QColor(40, 115, 220, 230))
        self._selectionRubber.setFillColor(QColor(40, 115, 220, 40))
        self._selectionRubber.setWidth(1)

    def setLayer(self, layer):
        self._layer = layer

    def flags(self):
        # QgsMapToolIdentify enables AllowZoomRect. QgsMapCanvas then consumes
        # Shift+mouse gestures for zooming before this selection tool sees
        # them, which made Shift-click require a second click. Selection mode
        # owns click and rectangle gestures, so it must not advertise that
        # zoom capability.
        return QgsMapTool.Flags()

    def canvasPressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._pressPosition = event.pos()
        self._dragging = False
        self._selectionRubber.reset(Qgis.GeometryType.Polygon)

    def canvasMoveEvent(self, event):
        if self._pressPosition is None:
            return
        distance = (event.pos() - self._pressPosition).manhattanLength()
        if distance < QApplication.startDragDistance():
            return
        self._dragging = True
        rectangle = QRect(self._pressPosition, event.pos()).normalized()
        self._selectionRubber.setToCanvasRectangle(rectangle)

    def canvasReleaseEvent(self, event):
        if (
            event.button() != Qt.MouseButton.LeftButton
            or self._pressPosition is None
        ):
            return
        try:
            if self._layer is None:
                return
            if self._dragging:
                feature_ids = self._rectangle_feature_ids(event.pos())
            else:
                feature_ids = self._click_feature_ids(event.pos())
            self.selectionRequested.emit(feature_ids, event.modifiers())
        finally:
            self._pressPosition = None
            self._dragging = False
            self._selectionRubber.reset(Qgis.GeometryType.Polygon)

    def deactivate(self):
        self._pressPosition = None
        self._dragging = False
        self._selectionRubber.reset(Qgis.GeometryType.Polygon)
        super().deactivate()

    def _click_feature_ids(self, position):
        results = self.identify(
            position.x(),
            position.y(),
            [self._layer],
            QgsMapToolIdentify.IdentifyMode.TopDownStopAtFirst,
        )
        for result in results:
            if result.mLayer is self._layer:
                return [result.mFeature.id()]
        return []

    def _rectangle_feature_ids(self, position):
        rectangle = QRect(self._pressPosition, position).normalized()
        top_left = self.toMapCoordinates(rectangle.topLeft())
        bottom_right = self.toMapCoordinates(rectangle.bottomRight())
        map_rectangle = QgsRectangle(
            min(top_left.x(), bottom_right.x()),
            min(top_left.y(), bottom_right.y()),
            max(top_left.x(), bottom_right.x()),
            max(top_left.y(), bottom_right.y()),
        )
        geometry = QgsGeometry.fromRect(map_rectangle)
        results = self.identify(
            geometry,
            QgsMapToolIdentify.IdentifyMode.TopDownAll,
            [self._layer],
            QgsMapToolIdentify.Type.VectorLayer,
        )
        return list(
            dict.fromkeys(
                result.mFeature.id()
                for result in results
                if result.mLayer is self._layer
            )
        )


class LandscapeExplorerDialog(QDialog):
    languageChanged = pyqtSignal()

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        # One text size whatever QGIS's font size is, so the layout holds
        # (the system's display scaling still applies): see ui_fonts.
        use_plugin_font(self)
        self.iface = iface
        self.mainCanvas = iface.mapCanvas()
        self._previewAoiLayer = None
        # The preview draws the project layers themselves; while this window
        # is in front their scale limits are lifted (see preview_scale).
        self._scaleSuspender = ScaleLimitSuspender()
        # Layer-panel visibility changes come in bursts (a group and its
        # children); redraw the preview once after them.
        self._previewLayersTimer = QTimer(self)
        self._previewLayersTimer.setSingleShot(True)
        self._previewLayersTimer.setInterval(0)
        self._previewLayersTimer.timeout.connect(self._update_preview_layers)
        # Analysis management: the analysis layers drawn in the preview are
        # put on in the QGIS layer panel, so the main map shows them too.
        self._mainLayersTimer = QTimer(self)
        self._mainLayersTimer.setSingleShot(True)
        self._mainLayersTimer.setInterval(0)
        self._mainLayersTimer.timeout.connect(
            self._write_analysis_visibility
        )
        # Set when the layer panel changed while the window was closed.
        self._previewLayersPending = False
        # The project layers in the preview, top first. In analysis
        # management the canvas draws XYZ tile layers from copies fixed to the
        # export's zoom level (see preview_tiles); exports and the temporary
        # changes use these project layers.
        self._previewSourceLayers = []
        # source layer id -> (zoom, copy), and style watches on the sources
        self._previewTileCopies = {}
        self._tileCopyWatches = {}
        # source layer id -> (what decided the zoom, zoom), and the searches
        # under way: source layer id -> (what decides it, ExportZoomFinder)
        self._tileZooms = {}
        self._tileZoomFinders = {}
        # Analysis management: the package being managed, the explore view
        # to return to, and choices waiting for a rebuilt (language) window.
        self._managementPackagePath = None
        self._managementExtent = None
        self._managementMargin = False
        self._explorePreviewView = None
        self._pendingManagement = None
        # Set when this window replaces one in another language: the user
        # was already asked about the previous analysis.
        self._rebuiltForLanguage = False
        # True while an export takes the preview's layers (see _begin_export).
        self._exportStarting = False
        # Last known order of this window and the QGIS main window.
        self._lastInFront = False
        self._aoiChoicesInitialized = False
        self._previewInitialized = False
        self._previewLandscape = False
        self._previewVerticalChrome = None
        self._previewPanelMinimumWidth = None
        self._previewStackCompact = False
        self._compactPreviewHeight = None
        self._showLinuxRestoreControl = sys.platform.startswith("linux")
        self._pendingPreviewView = None
        self._pendingInspectionRefresh = False
        self._terrainWorker = None
        # Memory an analysis is expected to take (set before it runs).
        self._memoryNeed = None
        self._overwritePackagePath = None
        self._resizePreviewExtent = None
        self._stablePreviewExtent = None
        self._adjustingWindowWidth = False
        self._applyingASeriesLayout = False
        self._windowStateSettling = False
        # Last normal (not maximised / full-screen) geometry, recorded by the
        # dialog itself. Qt's normalGeometry() can end up screen-sized when a
        # window manager delivers the maximised size before the state change,
        # and restoring to it then leaves the window full-screen sized.
        self._lastNormalGeometry = None
        self._restoringFromScreenState = False
        self._finishingWindowInteraction = False
        self._previewFrozenForWindowChange = False
        self._previewResizeTimer = QTimer(self)
        self._previewResizeTimer.setSingleShot(True)
        self._previewResizeTimer.setInterval(140)
        self._previewResizeTimer.timeout.connect(
            lambda: self._restore_resized_preview_extent(final=True)
        )
        self._aSeriesLayoutTimer = QTimer(self)
        self._aSeriesLayoutTimer.setSingleShot(True)
        # A zero-delay pass runs after the current native resize/state event
        # queue has settled. This keeps normal-window constraints out of a
        # maximize/full-screen transition whose Resize event may arrive first.
        self._aSeriesLayoutTimer.setInterval(0)
        self._aSeriesLayoutTimer.timeout.connect(self._apply_a_series_layout)
        self._windowInteractionTimer = QTimer(self)
        self._windowInteractionTimer.setSingleShot(True)
        self._windowInteractionTimer.setInterval(140)
        self._windowInteractionTimer.timeout.connect(
            self._finish_window_interaction
        )
        self._windowStateTimer = QTimer(self)
        self._windowStateTimer.setSingleShot(True)
        self._windowStateTimer.setInterval(250)
        self._windowStateTimer.timeout.connect(
            self._finish_window_state_transition
        )

        self.setWindowTitle(PLUGIN_NAME)
        flags = (
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        if sys.platform == "darwin":
            # macOS: Qt makes a plain window a full-screen "primary" window
            # (NSWindowCollectionBehaviorFullScreenPrimary), so with QGIS in
            # full screen it opens in a full-screen Space of its own. With
            # CustomizeWindowHint (and no full-screen button hint) Qt makes it
            # an "auxiliary" window, shown in the same Space as full-screen
            # QGIS; the green button then zooms instead of going full screen.
            # Customized hints need the title bar hints given explicitly.
            flags |= (
                Qt.WindowType.CustomizeWindowHint
                | Qt.WindowType.WindowTitleHint
                | Qt.WindowType.WindowSystemMenuHint
            )
        self.setWindowFlags(flags)
        # Use a roomy hidden staging width so Qt can resolve the right-panel
        # reservation before the A-series left width is calculated. The final
        # startup width is applied below, still before the first show().
        self.resize(1200, 590)

        self._controlKeys = focus_order.ControlKeys(self)
        main = QVBoxLayout(self)
        self.columnsSplitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.columnsSplitter.setChildrenCollapsible(False)
        self.columnsSplitter.setHandleWidth(main.spacing())
        self.previewPanel = self._build_preview_panel()
        self.controlPanel = self._build_control_panel()
        self.controlPanel.setMinimumWidth(CONTROL_PANEL_MIN_WIDTH)
        self.columnsSplitter.addWidget(self.previewPanel)
        self.columnsSplitter.addWidget(self.controlPanel)
        self.columnsSplitter.setStretchFactor(0, 0)
        self.columnsSplitter.setStretchFactor(1, 1)
        self.columnsSplitter.handle(1).setEnabled(False)
        main.addWidget(self.columnsSplitter, 1)
        # Sizes measured from the text (in the plugin's fixed text size).
        self._apply_font_sizes()

        self.demSourceCombo.currentIndexChanged.connect(
            self._dem_source_changed
        )
        # Choosing a local DEM (by the user, not restored state) fits the
        # preview to the whole DEM.
        self.demSourceCombo.activated.connect(self._dem_source_activated)
        self.localDemBrowseButton.clicked.connect(
            self._choose_local_dem_directory
        )
        self.localDemCombo.activated.connect(self._choose_local_dem_candidate)
        self.previewCanvas.extentsChanged.connect(
            self._demAvailabilityTimer.start
        )
        self.runButton.clicked.connect(self._run_analysis)
        self.loadAnalysisButton.clicked.connect(self._load_selected_analysis)
        self.closeButton.clicked.connect(self._close_and_clear)
        self.languageButton.clicked.connect(self._switch_language)
        self.aoiLayerCombo.layerChanged.connect(self._aoi_layer_changed)
        self.selectedOnlyCheck.toggled.connect(self._selected_only_toggled)
        # With all features in use, the outline shows those in view: drawn
        # again (once the view settles) when the preview moves.
        self._outlineTimer = QTimer(self)
        self._outlineTimer.setSingleShot(True)
        self._outlineTimer.setInterval(250)
        self._outlineTimer.timeout.connect(self._refresh_preview_polygon)
        self.previewCanvas.extentsChanged.connect(self._queue_outline_for_view)
        self.polygonAreaRadio.toggled.connect(self._area_mode_changed)
        self.mapExtentAreaRadio.toggled.connect(self._area_mode_changed)
        # Only a user switch clears the selection (not restoring a state).
        self.mapExtentAreaRadio.clicked.connect(
            self._clear_area_selection_for_extent
        )
        self.watershedCheck.toggled.connect(self._watershed_toggled)
        self.overlayLayerCombo.layerChanged.connect(
            self._update_preview_layers
        )
        self.baseMapCombo.layerChanged.connect(self._update_preview_layers)
        # Only explicit user choices are stored in the project, so automatic
        # defaults do not mark the project as modified.
        # Each combo stores only its own choice, so automatic defaults of the
        # others are not frozen into the project.
        for key, combo in self._stored_layer_combos():
            combo.activated.connect(
                lambda _index, key=key, combo=combo: self._store_layer_choice(
                    key, combo
                )
            )
        # The on/off buttons: a layer is on when chosen; clicks are kept in
        # the project and given back to the layer (see LayerVisibilityButton).
        for button, combo, key in self._visibility_choices():
            combo.layerChanged.connect(
                lambda *_args, button=button, combo=combo, key=key: (
                    button.setWanted(self._stored_on(key, combo))
                )
            )
            combo.activated.connect(
                lambda _index, button=button, combo=combo, key=key: (
                    self._layer_chosen(button, combo, key)
                )
            )
            button.wantedChosen.connect(
                lambda on, key=key: self._store_on(key, on)
            )
        # Overlay, base map and optional layers are drawn only while they are
        # shown in the layer panel.
        QgsProject.instance().layerTreeRoot().visibilityChanged.connect(
            self._queue_preview_layers
        )
        # Coming back from another application to the QGIS main window does
        # not change this window's activation (it was inactive already), so
        # follow the application's focus too (see _in_front_of_main_window).
        QApplication.instance().focusWindowChanged.connect(
            self._focus_window_changed
        )
        stored_paper = QgsProject.instance().readEntry(
            _PROJECT_SCOPE, _PAPER_KEY, ""
        )[0]
        if stored_paper in PAPER_SIZES_MM:
            self.paperSizeCombo.setCurrentIndex(
                self.paperSizeCombo.findData(stored_paper)
            )
        stored_dpi, dpi_ok = QgsProject.instance().readNumEntry(
            _PROJECT_SCOPE, _EXPORT_DPI_KEY, DEFAULT_EXPORT_DPI
        )
        if dpi_ok:
            self.exportDpiCombo.setDpi(stored_dpi)
        stored_geopdf_dpi, geopdf_dpi_ok = QgsProject.instance().readNumEntry(
            _PROJECT_SCOPE, _GEOPDF_DPI_KEY, DEFAULT_GEOPDF_DPI
        )
        if geopdf_dpi_ok:
            self.geoPdfDpiCombo.setDpi(stored_geopdf_dpi)
        self._update_dpi_guides()
        self.paperSizeCombo.currentIndexChanged.connect(self._paper_changed)
        self.paperSizeCombo.activated.connect(
            lambda _i: QgsProject.instance().writeEntry(
                _PROJECT_SCOPE, _PAPER_KEY, self._paper_name()
            )
        )
        self.exportDpiCombo.dpiChosen.connect(
            lambda dpi: QgsProject.instance().writeEntry(
                _PROJECT_SCOPE, _EXPORT_DPI_KEY, dpi
            )
        )
        self.geoPdfDpiCombo.dpiChosen.connect(
            lambda dpi: QgsProject.instance().writeEntry(
                _PROJECT_SCOPE, _GEOPDF_DPI_KEY, dpi
            )
        )
        # The preview shows the paper output: its tile maps follow the
        # GeoPDF resolution.
        self.geoPdfDpiCombo.currentIndexChanged.connect(
            self._previewLayersTimer.start
        )
        self.managementPanel.exitRequested.connect(
            self._finish_management_by_user
        )
        self.managementPanel.renameRequested.connect(self._rename_analysis)
        self.managementPanel.layersChanged.connect(self._update_preview_layers)
        # What decides which analysis layers the preview draws: the ticks
        # (also when analysis management starts), and the base map and the
        # overlay with their on/off (an analysis layer can be chosen there).
        self.managementPanel.layersChanged.connect(
            lambda: self._mainLayersTimer.start()
        )
        for button, combo in (
            (self.baseVisibilityButton, self.baseMapCombo),
            (self.overlayVisibilityButton, self.overlayLayerCombo),
        ):
            combo.layerChanged.connect(
                lambda *_args: self._mainLayersTimer.start()
            )
            combo.activated.connect(
                lambda *_args: self._mainLayersTimer.start()
            )
            button.wantedChosen.connect(
                lambda *_args: self._mainLayersTimer.start()
            )
        self.managementPanel.restoreWindowButton.clicked.connect(
            self._restore_normal_window
        )
        # Swallows pan/zoom input while the preview is fixed to an analysis.
        self.previewCanvas.viewport().installEventFilter(self)
        self.previewCanvas.installEventFilter(self)
        self.previewFrame.canvasResizeStarted.connect(
            self._queue_preview_extent_restore
        )
        self.previewFrame.canvasResized.connect(self._queue_a_series_layout)
        self.previewFrame.canvasResized.connect(self._update_preview_status)
        self.previewCanvas.extentsChanged.connect(self._update_preview_status)
        self.previewCanvas.extentsChanged.connect(self._preview_extent_changed)
        # Not wider than the whole earth (see _preview_zoom_out_limit), once
        # the view has settled; whether the preview is at that limit.
        self._previewAtLimit = False
        self._zoomOutTimer = QTimer(self)
        self._zoomOutTimer.setSingleShot(True)
        self._zoomOutTimer.setInterval(0)
        self._zoomOutTimer.timeout.connect(self._apply_zoom_out_limit)
        self.previewCanvas.extentsChanged.connect(self._queue_zoom_out_limit)
        self.mainViewButton.clicked.connect(self._sync_preview_from_main)
        # The preview has its own paper extent, but a project CRS change must
        # not leave a new analysis in the previous project's CRS.
        self.mainCanvas.destinationCrsChanged.connect(
            self._queue_main_crs_sync
        )
        # Layer lists follow the project, once per burst of changes (adding
        # an analysis changes the layer tree many times in a row) and only
        # while the window is shown (see _queue_layer_choices).
        self._layerChoicesTimer = QTimer(self)
        self._layerChoicesTimer.setSingleShot(True)
        self._layerChoicesTimer.setInterval(50)
        self._layerChoicesTimer.timeout.connect(
            self._refresh_preview_layer_choices
        )
        self._layerChoicesPending = False
        QgsProject.instance().layersAdded.connect(self._queue_layer_choices)
        QgsProject.instance().layersRemoved.connect(self._queue_layer_choices)
        QgsProject.instance().layerTreeRoot().layerOrderChanged.connect(
            self._queue_layer_choices
        )
        QgsProject.instance().readProject.connect(self._project_was_read)
        self._dem_source_changed()
        self._refresh_saved_analyses()
        self._refresh_preview_layer_choices()
        self._aoi_layer_changed(self.aoiLayerCombo.currentLayer())
        self._area_mode_changed()
        self._update_management_controls()
        stored_landscape = self._stored_preview_landscape()
        if stored_landscape:
            # Before the first show, so the window width is computed for it.
            self._set_preview_orientation(True, adjust_window=False)
        self._apply_startup_window_width()
        QTimer.singleShot(0, self._finish_initial_layout)

    def _build_preview_panel(self):
        panel = QWidget(self)
        panel.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.previewPanelLayout = layout

        preview_box = QGroupBox(tr("Map preview", "地図プレビュー"), panel)
        preview_layout = QVBoxLayout(preview_box)
        self.previewBox = preview_box
        self.previewBoxLayout = preview_layout

        self.previewFrame = ASeriesPortraitPreview(preview_box)
        self.previewCanvas = self.previewFrame.canvas
        self.previewPanTool = QgsMapToolPan(self.previewCanvas)
        self.previewSelectTool = PreviewPolygonSelectionTool(
            self.previewCanvas
        )
        self.previewSelectTool.selectionRequested.connect(
            self._select_preview_polygons
        )
        self.previewCanvas.setMapTool(self.previewPanTool)
        preview_layout.addWidget(self.previewFrame, 1)

        # The centre snap's red cross (see _centre_snap_event).
        self._snapMarker = QgsVertexMarker(self.previewCanvas)
        self._snapMarker.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
        self._snapMarker.setColor(QColor(255, 0, 0, 255))
        self._snapMarker.setIconSize(18)
        self._snapMarker.setPenWidth(2)
        self._snapMarker.hide()

        self.previewRubber = QgsRubberBand(
            self.previewCanvas, Qgis.GeometryType.Polygon
        )
        # Fill only: no outline, so many neighbouring polygons stay light to
        # draw and the map under them stays readable.
        self.previewRubber.setStrokeColor(QColor(0, 0, 0, 0))
        self.previewRubber.setFillColor(QColor(255, 151, 54, 80))
        self.previewRubber.setWidth(0)

        # Where the chosen local DEM file (or the QLAE folder's tiles) holds
        # values: a thin outline and a coarse, thin mesh (mesh_overlay.py).
        self.localDemRubber = MeshOverlay(self.previewCanvas)
        # The region a regional network source is offered for, beside its mesh.
        self.regionRubber = region_outline(self.previewCanvas)
        # The same mesh for where a regional network source has data.
        self._coverageView = CoverageView(
            self,
            self._coverage_changed,
            self._coverage_new_tiles,
            self._coverage_failed,
        )

        status_row = QWidget(preview_box)
        status_layout = QHBoxLayout(status_row)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(4)
        # The area the preview shows: made here, put in the Region box
        # (_build_profile_box, at the right of the region's line).
        self.previewStatusLabel = QLabel(status_row)
        self.previewStatusLabel.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop
        )
        self.previewStatusLabel.setStyleSheet("color: palette(text);")
        self.previewScaleLabel = QLabel(
            tr("Paper scale", "紙面縮尺"), status_row
        )
        self.previewScaleCombo = QgsScaleComboBox(status_row)
        self.previewScaleCombo.updateScales(
            ["1:{}".format(scale) for scale in PREVIEW_SCALES]
        )
        # Written as the box shows its scale (1:10,000). updateScales writes
        # them its own way (1:10000) whatever it is given, so the items are
        # rewritten after it; QGIS still reads 1:10,000 when one is chosen
        # (checked with QGIS 4.2, 2026-11-30).
        for index, scale in enumerate(PREVIEW_SCALES):
            self.previewScaleCombo.setItemText(index, "1:{:,}".format(scale))
        # Only the listed scales are chosen here; the box shows any scale
        # the preview has (from the main map or a paper size). Centred, with
        # no frame: the text and the button to choose (width set in
        # _apply_font_sizes).
        self.previewScaleCombo.lineEdit().setReadOnly(True)
        self.previewScaleCombo.lineEdit().setAlignment(
            Qt.AlignmentFlag.AlignCenter
        )
        self.previewScaleCombo.setFrame(False)
        self.previewScaleCombo.lineEdit().setFrame(False)
        # The row's own background behind the text, not an entry field's
        # white. The palette alone was not followed (the window's style
        # sheet is in use), so the text field is made transparent; only the
        # field, so the style still draws the combo's button.
        palette = self.previewScaleCombo.palette()
        palette.setColor(
            QPalette.ColorRole.Base, palette.color(QPalette.ColorRole.Window)
        )
        self.previewScaleCombo.setPalette(palette)
        self.previewScaleCombo.lineEdit().setStyleSheet(
            "QLineEdit { background: transparent; border: none; }"
        )
        self.previewScaleCombo.setToolTip(
            tr(
                "The scale on the paper. Choose one of the listed scales; "
                "the main map's button and the paper size also set it.",
                "紙の上の縮尺です。一覧から選べます。メイン地図から取得する"
                "ボタンとAサイズの変更でも変わります。",
            )
        )
        self.previewScaleCombo.scaleChanged.connect(
            self._preview_scale_chosen
        )
        # Analysis management: the scale as text only (the preview is fixed
        # to the analysis; nothing to choose), in place of the box: as
        # large as the box, the text in the box's own text field rectangle,
        # so 1:… stands where the box shows it (_update_preview_status).
        self.previewManagedScale = QWidget(status_row)
        self.previewManagedScaleLabel = QLabel(self.previewManagedScale)
        self.previewManagedScaleLabel.setAlignment(
            Qt.AlignmentFlag.AlignCenter
        )
        self.previewManagedScaleLabel.setStyleSheet("color: palette(text);")
        self.previewManagedScale.setVisible(False)
        self.previewOrientationButton = QToolButton(status_row)
        self.previewOrientationButton.setAutoRaise(True)
        self.previewOrientationButton.clicked.connect(
            self._toggle_preview_orientation
        )
        self._update_preview_orientation_button()
        self.previewToolPanel = self._build_preview_tool_panel(status_row)
        self.mainViewButton = QToolButton(status_row)
        # The pair of icons QGIS print layouts use to match a map item and
        # the main map: arrow into the frame here, out of it in
        # toMainViewButton.
        self.mainViewButton.setIcon(
            QgsApplication.getThemeIcon("/mActionSetToCanvasExtent.svg")
        )
        self.mainViewButton.setAutoRaise(True)
        self.mainViewButton.setToolTip(
            tr(
                "Get the centre, CRS and scale from the QGIS main map.",
                "QGISメイン地図から中心・座標系・縮尺を取得します。",
            )
        )
        # The preview is a reduced picture of this sheet: line widths and the
        # scale shown follow the paper, and the GeoPDF is made on it.
        self.paperSizeCombo = QComboBox(status_row)
        for name in PAPER_SIZES_MM:
            self.paperSizeCombo.addItem(name, name)
        self.paperSizeCombo.setCurrentIndex(
            self.paperSizeCombo.findData(DEFAULT_PAPER)
        )
        self.paperSizeCombo.setToolTip(
            tr(
                "Changing the paper size changes the paper scale. "
                "The GeoPDF and image use the selected size.",
                "Aサイズを変えると紙面縮尺が変わります。GeoPDFと画像にも選んだ大きさを使います。",
            )
        )
        # The paper scale on the left (in the box QGIS has under its main
        # map; in analysis management as text in its place), the paper and
        # the buttons on the right.
        right = QWidget(status_row)
        right_layout = QHBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        right_layout.addStretch(1)
        # The label and the box as one group (in analysis management the
        # text stand-in for the box).
        self.previewScaleGroup = QWidget(status_row)
        group_layout = QHBoxLayout(self.previewScaleGroup)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(4)
        group_layout.addWidget(self.previewScaleLabel)
        group_layout.addWidget(self.previewScaleCombo)
        group_layout.addWidget(self.previewManagedScale)
        status_layout.addWidget(self.previewScaleGroup)
        status_layout.addWidget(right, 1)
        right_layout.addWidget(self.paperSizeCombo)
        right_layout.addWidget(self.previewOrientationButton)
        right_layout.addWidget(
            self.previewToolPanel, 0, Qt.AlignmentFlag.AlignRight
        )
        right_layout.addWidget(self.mainViewButton)
        # The other way, from the preview to the main map (both modes; in
        # analysis management the only sync, the preview being fixed).
        self.toMainViewButton = QToolButton(status_row)
        self.toMainViewButton.setIcon(
            QgsApplication.getThemeIcon("/mActionViewExtentInCanvas.svg")
        )
        self.toMainViewButton.setAutoRaise(True)
        self.toMainViewButton.setToolTip(
            tr(
                "Set the QGIS main map to the preview's centre and scale.",
                "QGISメイン地図をプレビューの中心と縮尺に合わせます。",
            )
        )
        self.toMainViewButton.clicked.connect(self._sync_main_from_preview)
        right_layout.addWidget(self.toMainViewButton)
        preview_layout.addWidget(status_row)

        layout.addWidget(preview_box, 1)
        self.exportBox = self._build_export_box()
        layout.addWidget(self.exportBox)
        # The credit under the Export box, outside it, as in Forestry
        # Operations Lite.
        self.pluginCredit = QLabel("Developed by Avid Tree Work", panel)
        self.pluginCredit.setStyleSheet("color: #888; font-size: 8pt;")
        self.pluginCredit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.pluginCredit)
        layout.addStretch(0)
        return panel

    def _build_preview_tool_panel(self, parent):
        panel = QFrame(parent)
        panel.setObjectName("previewToolPanel")
        panel.setStyleSheet(
            "QFrame#previewToolPanel {"
            "background-color: palette(base);"
            "border: 1px solid palette(mid);"
            "border-radius: 3px;"
            "}"
        )
        tools = QHBoxLayout(panel)
        tools.setContentsMargins(2, 2, 2, 2)
        tools.setSpacing(1)

        self.mapNavigationButton = QToolButton(panel)
        self.mapNavigationButton.setIcon(
            QgsApplication.getThemeIcon("/mActionPan.svg")
        )
        self.mapNavigationButton.setCheckable(True)
        self.mapNavigationButton.setChecked(True)
        self.mapNavigationButton.setToolTip(
            tr("Map navigation (1)", "地図操作（1）")
        )

        self.polygonSelectButton = QToolButton(panel)
        self.polygonSelectButton.setIcon(
            QgsApplication.getThemeIcon("/mActionSelect.svg")
        )
        self.polygonSelectButton.setCheckable(True)
        self.polygonSelectButton.setToolTip(
            tr(
                ('Select polygon (2). Drag selects a range; Shift adds; '
                 'Ctrl selects or deselects.'),
                "ポリゴン選択（2）。ドラッグで範囲選択、Shiftで追加、Ctrlで選択または解除します。",
            )
        )

        self.clearSelectionButton = QToolButton(panel)
        self.clearSelectionButton.setIcon(
            QgsApplication.getThemeIcon("/mActionDeselectAll.svg")
        )
        self.clearSelectionButton.setToolTip(
            tr("Clear polygon selection", "ポリゴン選択を解除")
        )

        for button in (
            self.mapNavigationButton,
            self.polygonSelectButton,
            self.clearSelectionButton,
        ):
            button.setAutoRaise(True)
            tools.addWidget(button)

        self.previewToolButtonGroup = QButtonGroup(panel)
        self.previewToolButtonGroup.setExclusive(True)
        self.previewToolButtonGroup.addButton(self.mapNavigationButton)
        self.previewToolButtonGroup.addButton(self.polygonSelectButton)

        self.mapNavigationButton.clicked.connect(self._activate_map_navigation)
        self.polygonSelectButton.clicked.connect(
            self._activate_polygon_selection
        )
        self.clearSelectionButton.clicked.connect(
            self._clear_polygon_selection
        )

        self.mapNavigationShortcut = QShortcut(QKeySequence("1"), self)
        self.mapNavigationShortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.mapNavigationShortcut.activated.connect(
            self._activate_map_navigation
        )
        self.polygonSelectShortcut = QShortcut(QKeySequence("2"), self)
        self.polygonSelectShortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.polygonSelectShortcut.activated.connect(
            self._activate_polygon_selection
        )

        panel.adjustSize()
        return panel

    def _build_export_box(self):
        box = QGroupBox(tr("Export", "エクスポート"))
        grid = QGridLayout(box)
        # As the image button: it names its page size, and the button at its
        # right switches the size, remembered for the next time.
        self.exportLayoutButton = QPushButton(box)
        self.exportLayoutButton.setToolTip(
            tr(
                'Make a QGIS print layout of this analysis (map, legend, '
                'scale bar) '
                "and open it, for PDFs and printing. The button at the right "
                "switches the page size.",
                "この解析のQGIS印刷レイアウト（地図・凡例・縮尺記号など）を作って開きます。"
                "PDFや印刷に使います。ページの大きさは右のボタンで切り替えます。",
            )
        )
        self.exportLayoutButton.clicked.connect(self._export_print_layout)
        self.layoutPaperButton = StickyToolTipButton(box)
        self.layoutPaperButton.setIcon(
            QgsApplication.getThemeIcon("/mActionRefresh.svg")
        )
        self.layoutPaperButton.clicked.connect(self._next_layout_paper)
        self._update_layout_button()
        layout_cell = QHBoxLayout()
        layout_cell.setSpacing(4)
        layout_cell.addWidget(self.exportLayoutButton, 1)
        layout_cell.addWidget(self.layoutPaperButton)
        self.exportGeoPdfButton = QPushButton(tr("GeoPDF", "GeoPDF"), box)
        self.exportGeoPdfButton.setToolTip(
            tr(
                'Save what the preview shows as a GeoPDF on the chosen '
                'paper size '
                "(for Maps4QGIS and similar apps).",
                "プレビューに見えているものを、選んだ紙の大きさのGeoPDFにします"
                "（Maps4QGISなど用）。",
            )
        )
        self.exportGeoPdfButton.clicked.connect(self._export_geopdf)
        self.exportLayersButton = QPushButton(tr("Layers", "レイヤー"), box)
        self.exportLayersButton.setToolTip(
            tr(
                'Write the files of this analysis, with their styles, to '
                'the exports '
                "folder and put them in the layer panel as ordinary layers.",
                "この解析のファイルをスタイルと一緒にexportsフォルダへ書き出し、"
                "普通のレイヤーとしてレイヤーパネルに置きます。",
            )
        )
        self.exportLayersButton.clicked.connect(self._export_layers)
        # The image button names its format; the button at its right switches
        # the format in a loop (PNG, JPG, TIF), remembered for the next time.
        self.exportImageButton = QPushButton(box)
        self.exportImageButton.setToolTip(
            tr(
                'Save what the preview shows as an image on the chosen '
                'paper size '
                "and resolution, with a world file. The button at the right "
                "switches the format.",
                "プレビューに見えているものを、選んだ紙の大きさと解像度の画像にします"
                "（位置情報のワールドファイル付き）。形式は右のボタンで切り替えます。",
            )
        )
        self.exportImageButton.clicked.connect(self._export_image)
        self.imageFormatButton = StickyToolTipButton(box)
        self.imageFormatButton.setIcon(
            QgsApplication.getThemeIcon("/mActionRefresh.svg")
        )
        # Its tooltip (with the current format's character) follows the format.
        self.imageFormatButton.clicked.connect(self._next_image_format)
        self._imageFormat = _stored_image_format()
        self._update_image_button()
        image_cell = QHBoxLayout()
        image_cell.setSpacing(4)
        image_cell.addWidget(self.exportImageButton, 1)
        image_cell.addWidget(self.imageFormatButton)
        self._imageTask = None
        self._imageTaskLayers = []
        self._geoPdfTask = None
        self._maps4qgisPending = None
        self._maps4qgisPackageTask = None
        grid.addWidget(self.exportGeoPdfButton, 0, 0)
        grid.addLayout(image_cell, 0, 1)
        grid.addWidget(self.exportLayersButton, 1, 0)
        grid.addLayout(layout_cell, 1, 1)
        # One resolution each, in the columns of their buttons. A QGIS print
        # layout keeps its own export resolution (300 dpi unless changed).

        def dpi_column(label, default, tooltip):
            row = QHBoxLayout()
            row.addWidget(QLabel(label, box))
            combo = DpiComboBox(EXPORT_DPI_CHOICES, default, box)
            combo.setToolTip(
                tooltip
                + "\n"
                + tr(
                    '*: the guideline processing limit: the finest '
                    'resolution this paper is '
                    'exported at without the size warning (it changes '
                    'with the paper).',
                    "*：処理上限の目安です。この用紙で、大きさの警告なしに書き出せる"
                    "いちばん細かい解像度です（用紙で変わります）。",
                )
            )
            row.addWidget(combo, 1)
            return row, combo

        geopdf_row, self.geoPdfDpiCombo = dpi_column(
            tr("GeoPDF resolution", "GeoPDF 解像度"),
            DEFAULT_GEOPDF_DPI,
            tr(
                "Resolution of the GeoPDF's image parts (hillshade, base "
                'map, ...). '
                "The preview's tile maps follow it.",
                "GeoPDF の画像部分（陰影起伏・ベースマップなど）の解像度です。"
                "プレビューのタイル地図もこれに合わせます。",
            ),
        )
        image_row, self.exportDpiCombo = dpi_column(
            tr("Image resolution", "画像 解像度"),
            DEFAULT_EXPORT_DPI,
            tr(
                "Resolution of the exported image.",
                "書き出す画像の解像度です。",
            ),
        )
        grid.addLayout(geopdf_row, 2, 0)
        grid.addLayout(image_row, 2, 1)
        return box

    def _build_control_panel(self):
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        # The upper part switches between the analysis inputs and the
        # analysis-management panel. Preview layers, loading and the bottom
        # buttons below it are shared by both.
        self.controlStack = QStackedWidget(panel)
        explore_page = QWidget(self.controlStack)
        explore_layout = QVBoxLayout(explore_page)
        explore_layout.setContentsMargins(0, 0, 0, 0)
        self._build_explore_page(explore_layout)
        self.controlStack.addWidget(explore_page)
        self.managementPanel = AnalysisManagementPanel(self.controlStack)
        self.controlStack.addWidget(self.managementPanel)
        layout.addWidget(self.controlStack)
        # The preview layers follow the screen's own layer choices directly.
        layout.addLayout(self._build_preview_layer_area(panel))
        # (One label width for the optional-layer and preview-layer rows:
        # _apply_font_sizes.)
        # Shared status at the bottom: cleared on every screen switch so it
        # always describes the screen and data currently in use.
        layout.addWidget(self._build_result_box(), 1)
        layout.addLayout(self._build_buttons())
        return panel

    def _build_explore_page(self, layout):
        layout.addWidget(self._build_profile_box())
        layout.addWidget(self._build_area_box())
        terrain_row = QHBoxLayout()
        dem_column = QVBoxLayout()
        dem_column.addWidget(self._build_data_box(), 1)
        self.analysisNameBox = self._build_analysis_name_box()
        dem_column.addWidget(self.analysisNameBox)
        terrain_row.addLayout(dem_column, 1)
        analysis_column = QVBoxLayout()
        self.analysisBox = self._build_analysis_box()
        analysis_column.addWidget(self.analysisBox)
        analysis_column.addWidget(self._build_run_box())
        terrain_row.addLayout(analysis_column, 1)
        layout.addLayout(terrain_row)

    def _build_preview_layer_area(self, parent):
        """Stack the preview-layer row and the saved-analyses row."""

        area = QVBoxLayout()
        box = QGroupBox(tr("Preview layers", "プレビューレイヤー"), parent)
        row_layout = QHBoxLayout(box)

        # Built like the optional-layer row of analysis management, which
        # sits right above this row: the labels get one width (see
        # _build_right_panel), so the combos and buttons line up.
        self.overlayLayerCombo = LayerTreeOrderComboBox(box)
        self.overlayLayerCombo.setAllowEmptyLayer(True)
        overlay_label, self.overlayVisibilityButton = add_layer_choice(
            row_layout,
            tr("Overlay", "オーバーレイ"),
            self.overlayLayerCombo,
            box,
        )
        self.baseMapCombo = LayerTreeOrderComboBox(box)
        self.baseMapCombo.setAllowEmptyLayer(True)
        base_map_label, self.baseVisibilityButton = add_layer_choice(
            row_layout, tr("Base map", "ベースマップ"), self.baseMapCombo, box
        )
        self._previewLayerLabels = (overlay_label, base_map_label)

        self.baseMapBox = box
        area.addWidget(box)
        self.savedAnalysesBox = self._build_saved_analyses_box(parent)
        area.addWidget(self.savedAnalysesBox)
        return area

    def showEvent(self, event):
        super().showEvent(event)
        # The arrow keys stay with the control; no auto default buttons; a
        # link label is one stop (focus_order.py).
        self._controlKeys.watch(self)
        QTimer.singleShot(0, self._finish_initial_layout)
        if self._layerChoicesPending:
            # The project's layers changed while the window was closed.
            self._layerChoicesPending = False
            self._layerChoicesTimer.start()
        if self._previewLayersPending:
            self._previewLayersPending = False
            self._previewLayersTimer.start()

    def focusNextPrevChild(self, forward):
        # Tab: the left panel, then the right panel box by box
        # (focus_order.py).
        # In analysis management the preview is fixed to the analysis, with
        # nothing to do on it by keys: Tab passes it over.
        skip = (self.previewCanvas,) if self._in_management() else ()
        # 2. DEM, 3. Analysis, then the analysis name under 2. DEM, then 4.
        # Run.
        after = ((self.analysisNameBox, self.analysisBox),)
        return focus_order.move(
            self, forward, skip, after
        ) or super().focusNextPrevChild(forward)

    def _queue_preview_layers(self, *args):
        """Layer panel on/off changed: redraw the preview while it is shown."""

        del args
        if not self._alive():
            return
        if self.isVisible():
            self._previewLayersTimer.start()
        else:
            self._previewLayersPending = True

    def _queue_layer_choices(self, *args):
        """The project's layers changed: bring the layer lists up to date."""

        del args
        if not self._alive():
            return
        if self.isVisible():
            self._layerChoicesTimer.start()
        else:
            self._layerChoicesPending = True

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # A window maximised by the window manager without a state change
        # still needs the restore button.
        QTimer.singleShot(0, self._update_window_restore_button)
        if (
            not self._adjustingWindowWidth
            and not self._finishingWindowInteraction
        ):
            self._begin_window_interaction()
        # In a normal window the height determines the A-series width. Apply
        # that relationship in the same resize event so Qt and the window
        # manager always have a complete two-column layout before painting.
        # The top-level minimum is deferred until Qt has delivered any paired
        # WindowStateChange event.
        if not self._applyingASeriesLayout:
            self._apply_a_series_layout(
                event.size().height(), update_window_constraint=False
            )
            self._aSeriesLayoutTimer.start()

    def moveEvent(self, event):
        super().moveEvent(event)
        if (
            not self._adjustingWindowWidth
            and not self._finishingWindowInteraction
        ):
            self._begin_window_interaction()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            # Decide after the switch has finished: the window that takes the
            # focus may be one of this window's own dialogs.
            QTimer.singleShot(0, self._update_scale_suspension)
        if event.type() == QEvent.Type.WindowStateChange:
            screen_states = (
                Qt.WindowState.WindowMaximized
                | Qt.WindowState.WindowFullScreen
            )
            if (event.oldState() & screen_states) and not (
                self.windowState() & screen_states
            ):
                # Leaving maximised / full screen: put the recorded normal
                # geometry back once the state has settled.
                self._restoringFromScreenState = True
            self._windowStateSettling = True
            self._windowStateTimer.start()
            QTimer.singleShot(0, self._update_window_restore_button)

    def _update_window_restore_button(self):
        if not hasattr(self, "restoreWindowButton"):
            return
        # Also when the window fills the screen while Qt reports "normal":
        # on Xfce a window maximised from the title bar or a shortcut can be
        # out of step with Qt's state, and then needs this button too.
        show_restore = self._showLinuxRestoreControl and (
            self.isMaximized()
            or self.isFullScreen()
            or self._fills_available_screen()
        )
        self.restoreWindowButton.setVisible(show_restore)
        self.managementPanel.restoreWindowButton.setVisible(show_restore)

    def _restore_normal_window(self):
        if self.isMaximized() or self.isFullScreen():
            # The state change then runs the restore check after settling.
            self.showNormal()
            self.raise_()
            self.activateWindow()
        elif self._fills_available_screen():
            # Qt already reports "normal" (out of step with the window
            # manager), so no state change will follow: restore directly.
            self._restore_recorded_normal_geometry()

    def _close_and_clear(self):
        # The analysis layers stay in the project (and in the print layout);
        # they are swapped only when another analysis is loaded or run.
        self.save_window_geometry()
        self.hide()
        # Closing ends the plugin's temporary changes to the project layers
        # (the on/off choices themselves are kept).
        for button, _in_use in self._visibility_buttons():
            button.setApplied(False)
        self._scaleSuspender.restore()

    def reject(self):
        """Esc closes the window; the analysis layers stay."""

        self._close_and_clear()

    def _finish_window_state_transition(self):
        self._windowStateSettling = False
        self._aSeriesLayoutTimer.stop()
        if self._restoringFromScreenState:
            self._restoringFromScreenState = False
            self._restore_recorded_normal_geometry()
        self._apply_a_series_layout()
        self._record_normal_geometry()
        if self.isVisible() and not self.isMinimized():
            # Minimising alone should not forget that it was maximised.
            self.save_window_geometry()

    def _in_screen_state(self):
        return bool(
            self.windowState()
            & (
                Qt.WindowState.WindowMinimized
                | Qt.WindowState.WindowMaximized
                | Qt.WindowState.WindowFullScreen
            )
        )

    def _record_normal_geometry(self):
        ('Remember the geometry of a settled, normal, smaller-than-screen '
         'window.')

        if (
            self.isVisible()
            and not self._in_screen_state()
            and not self._windowStateSettling
            and not self._fills_available_screen()
        ):
            self._lastNormalGeometry = QRect(self.geometry())

    def _restore_recorded_normal_geometry(self):
        """After leaving maximised / full screen, return to the recorded size.

        Normally the window manager has already restored the window and this
        does nothing. It acts only when the window is still screen-sized.
        Measured on Xfce (xfwm4): Qt then reports a normal window while xfwm4
        still holds it maximised (a screen-sized window is maximised again by
        the window manager), and it refuses every resize. Showing the window
        again at the recorded geometry maps it afresh as a normal window and
        brings Qt and the window manager back in step (one brief flicker).
        """

        geometry = self._lastNormalGeometry
        if (
            geometry is None
            or self._in_screen_state()
            or not self._fills_available_screen()
        ):
            return
        _frame_height, _preview_width, required_width = (
            self._a_series_dimensions_for_height(geometry.height())
        )
        # Lower the width minimum first; the screen-sized minimum would
        # otherwise stop the window from shrinking.
        self.setMinimumWidth(
            min(required_width, self._available_screen_width())
        )
        self._adjustingWindowWidth = True
        try:
            self.hide()
            self.setWindowState(Qt.WindowState.WindowNoState)
            self.setGeometry(geometry)
            self.show()
            self.raise_()
            self.activateWindow()
        finally:
            self._adjustingWindowWidth = False

    def _begin_window_interaction(self):
        if not self.isVisible():
            return
        if not self._previewFrozenForWindowChange:
            self.previewCanvas.freeze(True)
            self._previewFrozenForWindowChange = True
        self._windowInteractionTimer.start()

    def _finish_window_interaction(self):
        self._finishingWindowInteraction = True
        try:
            self._aSeriesLayoutTimer.stop()
            self._apply_a_series_layout()
            self._aSeriesLayoutTimer.stop()
            self._previewResizeTimer.stop()
            self._restore_resized_preview_extent(final=True)
            self._record_normal_geometry()
            # Saved as soon as a move/resize settles, so the place is kept
            # even when QGIS quits with the window open.
            self.save_window_geometry()
        finally:
            if self._previewFrozenForWindowChange:
                self.previewCanvas.freeze(False)
                self._previewFrozenForWindowChange = False
                self.previewCanvas.refresh()
            self._finishingWindowInteraction = False

    def _finish_initial_layout(self):
        # QgsMapCanvas resets its viewport while being shown; restore the
        # opaque background once the visible viewport exists.
        self.previewCanvas.viewport().setAutoFillBackground(True)
        self._apply_a_series_layout()
        self._record_normal_geometry()
        if self._pendingPreviewView is not None:
            saved = self._pendingPreviewView
            self._pendingPreviewView = None
            QTimer.singleShot(
                0,
                lambda state=saved: self._restore_preview_and_sync_crs(state),
            )
        elif not self._previewInitialized:
            self._sync_preview_from_main()
        else:
            self._sync_preview_crs_from_main()
        if self._pendingManagement:
            # Queued after the explore view restore above.
            QTimer.singleShot(0, self._resume_pending_management)
        elif not self._rebuiltForLanguage:
            QTimer.singleShot(0, self._offer_previous_analysis)

    def _offer_previous_analysis(self):
        """Offer to open the analysis whose layers are in the project."""

        if (
            self._in_management()
            or self._terrainWorker is not None
            or getattr(self, "_offeringPrevious", False)
        ):
            return
        paths = [
            path
            for path in session.session_package_paths()
            if os.path.isfile(path)
        ]
        if not paths:
            return
        path = paths[0]
        try:
            name = packages.read_manifest(path).get(
                "analysis_name"
            ) or os.path.basename(path)
        except packages.PackageError:
            return
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Previous analysis", "前の解析"))
        box.setText(
            tr(
                ('The layers of the previous analysis “{}” are in the '
                 'project. Open it?'),
                "前の解析「{}」のレイヤーがプロジェクトにあります。開きますか？",
            ).format(name)
        )
        open_button = box.addButton(
            tr("Open", "開く"), QMessageBox.ButtonRole.AcceptRole
        )
        empty_button = box.addButton(
            tr("Start a new analysis", "新しく解析を始める"),
            QMessageBox.ButtonRole.RejectRole,
        )
        box.setDefaultButton(open_button)
        box.setEscapeButton(empty_button)
        self._offeringPrevious = True
        try:
            box.exec()
        finally:
            self._offeringPrevious = False
        if box.clickedButton() is open_button and self._enter_management(path):
            index = self.savedAnalysisCombo.findData(path)
            if index >= 0:
                self.savedAnalysisCombo.setCurrentIndex(index)
        elif box.clickedButton() is empty_button:
            # Starting empty, like finishing analysis management: take the
            # analysis layers out of the project (the ZIPs stay).
            self._remove_session_layers()

    def _set_hidden_child_geometry(self):
        ('Resolve nested child geometry while the top-level window is '
         'hidden.')

        self.layout().setGeometry(self.rect())
        splitter_height = self.columnsSplitter.height()
        available_width = (
            self.columnsSplitter.width() - self.columnsSplitter.handleWidth()
        )
        reserved_right_width = self.controlPanel.minimumWidth()
        staged_left_width = max(
            self._minimum_preview_panel_width(),
            available_width - reserved_right_width,
        )
        # A hidden QSplitter does not distribute newly available geometry
        # until its first show. Stage the two child sizes explicitly so the
        # nested preview layout can report its real height beforehand.
        self.previewPanel.resize(staged_left_width, splitter_height)
        self.controlPanel.resize(reserved_right_width, splitter_height)
        self.previewPanel.layout().setGeometry(self.previewPanel.rect())
        preview_box = self.previewFrame.parentWidget()
        preview_box.layout().setGeometry(preview_box.contentsRect())
        self.controlPanel.layout().setGeometry(self.controlPanel.rect())

    def _apply_a_series_layout(
        self, window_height=None, update_window_constraint=True
    ):
        """Apply the single height -> A width -> window-width relationship."""

        if (
            self._applyingASeriesLayout
            or not hasattr(self, "previewFrame")
            or self.previewFrame.height() <= 0
            or self._previewVerticalChrome is None
        ):
            return
        self._applyingASeriesLayout = True
        try:
            full_frame_height, desired_left_width, required_width = (
                self._a_series_dimensions_for_height(
                    self.height() if window_height is None else window_height
                )
            )
            blocked_window_states = (
                Qt.WindowState.WindowMinimized
                | Qt.WindowState.WindowMaximized
                | Qt.WindowState.WindowFullScreen
            )
            normal_window = (
                update_window_constraint
                and not self._windowStateSettling
                and not (self.windowState() & blocked_window_states)
                and not self._fills_available_screen()
            )
            if normal_window:
                bounded_required_width = min(
                    required_width, self._available_screen_width()
                )
                # This is the authoritative normal-window constraint. It runs
                # only after native resize/state events have been separated.
                if self.minimumWidth() != bounded_required_width:
                    self.setMinimumWidth(bounded_required_width)
                if self.width() < bounded_required_width:
                    self._adjustingWindowWidth = True
                    try:
                        self.resize(bounded_required_width, self.height())
                        self._keep_window_within_available_screen()
                    finally:
                        self._adjustingWindowWidth = False

            self.layout().activate()
            available_width = max(
                0,
                self.columnsSplitter.width()
                - self.columnsSplitter.handleWidth(),
            )
            reserved_right_width = self.controlPanel.minimumWidth()
            available_left_width = max(
                self._minimum_preview_panel_width(),
                available_width - reserved_right_width,
            )
            left_width = min(desired_left_width, available_left_width)

            # The splitter handle is intentionally disabled. Fixing the left
            # child to the calculated width makes that calculation the only
            # owner of the column boundary; the right child receives all
            # remaining space.
            if self.previewPanel.width() != left_width:
                self._adjustingWindowWidth = True
                try:
                    self.previewPanel.setFixedWidth(left_width)
                    self.columnsSplitter.setSizes(
                        [
                            left_width,
                            max(
                                reserved_right_width,
                                available_width - left_width,
                            ),
                        ]
                    )
                finally:
                    self._adjustingWindowWidth = False

            ratio = self.previewFrame.aspectRatio()
            chrome_width = self._preview_panel_chrome_width()
            available_frame_width = max(1, left_width - chrome_width)
            constrained = left_width < desired_left_width
            compact_height = min(
                full_frame_height,
                max(1, int(round(available_frame_width / ratio))),
            )
            # The same safe fallback applies to portrait and landscape: when
            # the screen cannot contain the requested width, keep the control
            # panel visible and place the spare space below the preview stack.
            self._set_preview_stack_compact(constrained, compact_height)
        finally:
            self._applyingASeriesLayout = False

    def _fills_available_screen(self):
        ('Return whether the current client size is a WM screen-sized '
         'state.')

        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return False
        available = screen.availableGeometry()
        # Xfce can deliver the maximized Resize before WindowStateChange. Do
        # not treat that one event as a user-resized normal window.
        return (
            self.width() >= available.width() - 2
            and self.height() >= available.height() - 2
        )

    def _keep_window_within_available_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        frame = self.frameGeometry()
        maximum_x = available.right() - frame.width() + 1
        target_x = max(available.left(), min(frame.left(), maximum_x))
        delta_x = target_x - frame.left()
        if delta_x:
            self.move(self.x() + delta_x, self.y())

    def _full_preview_height(self):
        if self._previewVerticalChrome is None:
            self._previewVerticalChrome = max(
                0, self.height() - self.previewFrame.height()
            )
        return max(
            ASeriesPortraitPreview._MIN_HEIGHT,
            self.height() - self._previewVerticalChrome,
        )

    def _minimum_preview_panel_width(self):
        ('Return the intrinsic left-panel minimum, not its current fixed '
         'width.')

        if self._previewPanelMinimumWidth is not None:
            return self._previewPanelMinimumWidth
        return self.previewPanel.minimumSizeHint().width()

    def _a_series_dimensions_for_height(self, window_height):
        ('Return frame height, left width and outer width for a window '
         'height.')

        full_frame_height = max(
            ASeriesPortraitPreview._MIN_HEIGHT,
            int(window_height) - self._previewVerticalChrome,
        )
        frame_width = max(
            ASeriesPortraitPreview._MIN_WIDTH,
            int(round(full_frame_height * self.previewFrame.aspectRatio())),
        )
        preview_width = self._preview_panel_width_for_frame(frame_width)
        return (
            full_frame_height,
            preview_width,
            self._required_window_width(preview_width),
        )

    def _preview_panel_chrome_width(self):
        chrome_width = self.previewPanel.width() - self.previewFrame.width()
        if chrome_width <= 0:
            margins = (
                self.previewFrame.parentWidget().layout().contentsMargins()
            )
            chrome_width = margins.left() + margins.right()
        return chrome_width

    def _set_preview_stack_compact(self, compact, frame_height=None):
        compact = bool(compact)
        target_height = int(frame_height or 0)
        if self._previewStackCompact == compact and (
            not compact or self._compactPreviewHeight == target_height
        ):
            return

        maximum_widget_size = 16777215
        self.previewBox.setMinimumHeight(0)
        self.previewBox.setMaximumHeight(maximum_widget_size)
        if compact:
            self.previewFrame.setFixedHeight(max(1, target_height))
            self.previewFrame.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            self.previewBox.setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
            )
            self.previewBoxLayout.invalidate()
            self.previewBoxLayout.activate()
            self.previewBox.setFixedHeight(self.previewBox.sizeHint().height())
            self.previewPanelLayout.setStretch(0, 0)
            self.previewPanelLayout.setStretch(2, 1)
            self._compactPreviewHeight = target_height
        else:
            self.previewFrame.setMinimumHeight(
                ASeriesPortraitPreview._MIN_HEIGHT
            )
            self.previewFrame.setMaximumHeight(maximum_widget_size)
            self.previewFrame.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            self.previewBox.setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
            )
            self.previewPanelLayout.setStretch(0, 1)
            self.previewPanelLayout.setStretch(2, 0)
            self._compactPreviewHeight = None
        self._previewStackCompact = compact
        self.previewPanelLayout.invalidate()
        self.previewPanelLayout.activate()

    # ----- Paper and export ------------------------------------------------

    def _paper_name(self):
        return self.paperSizeCombo.currentData() or DEFAULT_PAPER

    def _paper_size_mm(self):
        """(width, height) of the sheet in the current orientation."""

        short, long_ = PAPER_SIZES_MM[self._paper_name()]
        return (long_, short) if self._previewLandscape else (short, long_)

    def _sync_paper_magnification(self):
        """Draw the preview as the chosen sheet reduced to the frame.

        The canvas DPI is set so that its width stands for the paper width:
        line widths and text in mm then look as on the paper, and the scale
        QGIS reports is the scale on the paper. Callers set the extent next.
        """
        canvas = self.previewCanvas
        width_px = canvas.mapSettings().outputSize().width()
        if width_px <= 0:
            return
        device_dpi = canvas.mapSettings().outputDpi() / max(
            canvas.magnificationFactor(), 1e-9
        )
        if device_dpi <= 0:
            return
        paper_width_in = self._paper_size_mm()[0] / 25.4
        factor = (width_px / paper_width_in) / device_dpi
        # QGIS limits the magnification (0.1 at least); remember the wanted
        # value so the scale shown can still be the scale on the paper.
        self._desiredMagnification = factor
        if abs(factor - canvas.magnificationFactor()) > 1e-4:
            # The canvas reuses layer and label images while the extent and
            # the map units per pixel stay the same, whatever the DPI
            # (QgsMapRendererCache::updateParameters in 3.44): with the extent
            # fixed, labels kept the earlier sheet's size. Draw them anew.
            canvas.clearCache()
            canvas.setMagnificationFactor(factor)

    def _set_preview_extent(self, extent):
        """Show exactly this extent in the preview.

        With a magnification factor set, QgsMapCanvas widens an extent it is
        given by 1 / factor (measured with QGIS 3.44), so pass it pre-shrunk.
        """
        rectangle = QgsRectangle(extent)
        factor = self.previewCanvas.magnificationFactor()
        if factor > 0 and abs(factor - 1.0) > 1e-9:
            rectangle.scale(factor)
        self.previewCanvas.setExtent(rectangle)

    def _paper_changed(self, *args):
        del args
        extent = QgsRectangle(
            self._stablePreviewExtent or self.previewCanvas.extent()
        )
        if self._in_management():
            self._fit_preview_to_management_extent()
        else:
            self._sync_paper_magnification()
            if not extent.isEmpty():
                self._set_preview_extent(extent)
        self.previewCanvas.refresh()
        self._update_preview_status()
        self._update_dpi_guides()
        # The tile layers' zoom follows the new scale.
        self._previewLayersTimer.start()

    def _update_dpi_guides(self):
        """The resolution lists mark the processing guide of the paper."""

        guide = self._processing_limit_dpi()
        for combo in (self.geoPdfDpiCombo, self.exportDpiCombo):
            combo.setGuide(guide)

    def _processing_limit_dpi(self):
        """The plugin's processing limit for the paper: the finest
        resolution, in 50 dpi steps, whose sheet stays within
        LARGE_EXPORT_PIXELS. A limit of size, not a quality advice."""

        width_mm, height_mm = self._paper_size_mm()
        square_inches = (width_mm / 25.4) * (height_mm / 25.4)
        finest = math.sqrt(LARGE_EXPORT_PIXELS / square_inches)
        return max(
            LIMIT_DPI_STEP, int(finest // LIMIT_DPI_STEP) * LIMIT_DPI_STEP
        )

    def _checked_export_dpi(self, combo, title, size_text, very_large=False):
        """The resolution to export at, or None to stop.

        Above LARGE_EXPORT_PIXELS the user chooses: as it is, the processing
        limit (which then becomes the setting), or cancel. ``very_large``
        (one image over about 2 GB) makes the notice stronger; the choice
        stays with the user, since what a PC can do differs.
        """

        dpi = combo.dpi()
        width_mm, height_mm = self._paper_size_mm()
        width_px = int(round(width_mm / 25.4 * dpi))
        height_px = int(round(height_mm / 25.4 * dpi))
        if not very_large and width_px * height_px <= LARGE_EXPORT_PIXELS:
            return dpi
        limit = self._processing_limit_dpi()
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(
            QMessageBox.Icon.Critical
            if very_large
            else QMessageBox.Icon.Warning
        )
        box.setWindowTitle(title)
        box.setText(
            size_text.format(self._paper_name(), dpi, width_px, height_px)
        )
        guideline = tr(
            "This takes a long time and a lot of memory, so the plugin "
            "sets a guideline processing limit.",
            "時間とメモリを多く使うためプラグインで処理上限の目安を設けています。",
        )
        if very_large:
            guideline = (
                tr(
                    'One image goes over about 2 GB; a PC without enough '
                    'memory '
                    "may fail to export it.",
                    "1枚の画像が約2 GBを超えます。メモリが足りないPCでは書き出せないことがあります。",
                )
                + "\n"
                + guideline
            )
        box.setInformativeText(guideline)
        as_is = box.addButton(
            tr("Export as it is", "このまま書き出す"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        use_limit = box.addButton(
            tr(
                "Export at the processing limit ({} dpi)",
                "処理上限（{} dpi）で書き出す",
            ).format(limit),
            QMessageBox.ButtonRole.AcceptRole,
        )
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(use_limit)
        _keep_message_lines(box)
        box.exec()
        clicked = box.clickedButton()
        if clicked is as_is:
            return dpi
        if clicked is use_limit:
            combo.setDpi(limit)
            combo.dpiChosen.emit(limit)
            return limit
        return None

    def _show_status(self, text):
        """Put text in the Status panel and draw it now.

        Exports replace the previous result as soon as they start, and a
        step that keeps QGIS busy (the GeoPDF) would otherwise leave the
        old text on screen until it ends.
        """

        self.resultEdit.setPlainText(text)
        self.resultEdit.viewport().repaint()

    def _export_geopdf(self, *args):
        ('Save exactly what the preview shows as a GeoPDF on the paper '
         'size.')

        del args
        if (
            self._geoPdfTask is not None
            or self._maps4qgisPackageTask is not None
        ):
            return
        self._show_status(tr("Exporting a GeoPDF...", "GeoPDFを書き出します…"))
        cancelled = tr(
            "The GeoPDF export was cancelled.",
            "GeoPDFの書き出しを取り消しました。",
        )
        if not self._confirm_wms_export() or not self._confirm_field_crs():
            self._show_status(cancelled)
            return
        dpi = self._checked_export_dpi(
            self.geoPdfDpiCombo,
            tr("Large GeoPDF", "大きなGeoPDF"),
            tr(
                "{} at {} dpi makes images of {:,} × {:,} pixels.",
                "{}・{} dpiでは画像部分が{:,} × {:,}画素になります。",
            ),
        )
        if dpi is None:
            self._show_status(cancelled)
            return
        width_mm, height_mm = self._paper_size_mm()
        width_px = int(round(width_mm / 25.4 * dpi))
        height_px = int(round(height_mm / 25.4 * dpi))
        settings = QgsSettings()
        name = self.managementPanel.analysisNameLabel.text() or "preview"
        start_dir = settings.value(
            "qlae/geopdf_dir", QgsProject.instance().absolutePath(), type=str
        )
        path, _filter = QFileDialog.getSaveFileName(
            self,
            tr("Save GeoPDF", "GeoPDFを保存"),
            os.path.join(
                start_dir or "", "{}_{}.pdf".format(name, self._paper_name())
            ),
            "PDF (*.pdf)",
        )
        if not path:
            self._show_status(cancelled)
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        settings.setValue("qlae/geopdf_dir", os.path.dirname(path))
        # In analysis management (where Export is available) the GeoPDF also
        # goes into the analysis ZIP with its DEM, as for Maps4QGIS, so the
        # ZIP alone gives Maps4QGIS both.
        if self._managementPackagePath:
            self._start_packaged_geopdf(
                self._managementPackagePath, dpi, copy_to=path
            )
            return
        self._start_geopdf_task(path, dpi, width_px, height_px)

    def _start_geopdf_task(
        self, path, dpi, width_px, height_px, finished=None
    ):
        """Make the GeoPDF in the background (see geopdf_task)."""

        del width_px, height_px
        source_settings = self.previewCanvas.mapSettings()
        heading = tr(
            "Making GeoPDF ({}, {} dpi)",
            "GeoPDFを作成しています（{}・{} dpi）",
        ).format(self._paper_name(), dpi)
        self._show_status(heading + tr("...", "…"))
        # The layers are cloned with the temporary changes in them.
        self._begin_export()
        try:
            task = GeoPdfTask(
                path,
                self._paper_size_mm(),
                dpi,
                self._previewSourceLayers,
                self.previewCanvas.extent(),
                source_settings.destinationCrs(),
                source_settings.transformContext(),
                source_settings.flags(),
            )
        finally:
            self._end_export()

        def part_started(number, total, name, labels):
            if sip.isdeleted(self):
                return
            what = (
                tr("labels of “{}”", "「{}」のラベル")
                if labels
                else tr("“{}”", "「{}」")
            ).format(name)
            self._show_status(
                heading
                + "\n"
                + tr("Drawing {}/{}: {}", "描画 {}/{}：{}").format(
                    number, total, what
                )
            )

        def composing():
            if not sip.isdeleted(self):
                self._show_status(
                    heading
                    + "\n"
                    + tr(
                        "Putting the layers together into one PDF...",
                        "レイヤーを1つのPDFにまとめています…",
                    )
                )

        task.partStarted.connect(part_started)
        task.composing.connect(composing)
        task.taskCompleted.connect(
            lambda: self._geopdf_task_finished(task, True, finished)
        )
        task.taskTerminated.connect(
            lambda: self._geopdf_task_finished(task, False, finished)
        )
        self._geoPdfTask = task
        self.exportGeoPdfButton.setEnabled(False)
        self.languageButton.setEnabled(False)
        if finished is not None:
            self.maps4qgisLink.setEnabled(False)
        QgsApplication.taskManager().addTask(task)

    def _geopdf_task_finished(self, task, ok, finished=None):
        self._geoPdfTask = None
        if sip.isdeleted(self):
            return
        self.exportGeoPdfButton.setEnabled(True)
        if finished is None:
            self.languageButton.setEnabled(True)
        if ok:
            self._show_status(
                tr("GeoPDF saved: {}", "GeoPDFを保存しました：{}").format(
                    task.path
                )
            )
        elif task.isCanceled():
            self._show_status(
                tr(
                    "The GeoPDF export was cancelled.",
                    "GeoPDFの書き出しを取り消しました。",
                )
            )
        else:
            self._show_status(
                tr(
                    "The GeoPDF could not be made: {}",
                    "GeoPDFを作成できませんでした：{}",
                ).format(task.errorMessage)
            )
        if finished is not None:
            finished(task, ok)

    def _export_layers(self, *args):
        """Write the analysis files out of the ZIP and place them as layers.

        The files go to exports/<analysis name>/ beside the analyses folder,
        each with its style (.qml of the same name, which QGIS also reads when
        the file is added by hand). The layers are ordinary layers, apart from
        the plugin's group: the plugin never removes or swaps them.
        """
        del args
        package_path = self._managementPackagePath
        if not package_path:
            return
        self._show_status(
            tr("Exporting the layers...", "レイヤーを書き出しています…")
        )
        project = QgsProject.instance()
        folder = packages.export_directory(package_path)
        folder_key = os.path.normcase(os.path.abspath(folder)) + os.sep
        placed = [
            layer
            for layer in project.mapLayers().values()
            if os.path.normcase(
                os.path.abspath(layer.source().split("|", 1)[0])
            ).startswith(folder_key)
        ]
        if placed:
            # Files in use cannot be replaced (Windows); one export at a time.
            self.resultEdit.setPlainText(
                tr(
                    ('Already exported. The layers are in the project; '
                     'the files are in\n{}'),
                    "既にエクスポート済です。レイヤーはプロジェクトにあり、ファイルは次の場所です。\n{}",
                ).format(folder)
            )
            return
        try:
            manifest = packages.read_manifest(package_path)
        except packages.PackageError as error:
            self.resultEdit.setPlainText(str(error))
            return
        name = (
            manifest.get("analysis_name")
            or os.path.splitext(os.path.basename(package_path))[0]
        )
        rewritten = os.path.isdir(folder) and bool(os.listdir(folder))
        try:
            written = _extract_analysis_files(package_path, manifest, folder)
        except (OSError, zipfile.BadZipFile) as error:
            self.resultEdit.setPlainText(
                tr(
                    "The layers could not be exported: {}",
                    "レイヤーを書き出せませんでした：{}",
                ).format(error)
            )
            return
        # Same order, look and visibility as the analysis group.
        group_node = _package_layer_group(package_path)
        sources = []
        parent_is_regional = {}
        if group_node is not None:
            for node in group_node.findLayers():
                if node.layer() is not None:
                    parent = node.parent()
                    sub = parent.name() if parent is not group_node else ""
                    sources.append((node.layer(), node.isVisible(), sub))
                    parent_is_regional[node.layer().id()] = bool(
                        parent.customProperty(REGIONAL_GROUP_PROPERTY)
                    )
        root = project.layerTreeRoot()
        plugin_first = (
            bool(root.children())
            and isinstance(root.children()[0], QgsLayerTreeGroup)
            and root.children()[0].name() == PLUGIN_NAME
        )
        group = root.insertGroup(1 if plugin_first else 0, name)
        sub_groups = {}
        count = 0
        for source, visible, sub in sources:
            member = _layer_member(source, package_path)
            path = written.get(member)
            if not path:
                continue
            style_path = os.path.splitext(path)[0] + ".qml"
            if parent_is_regional.get(source.id()):
                # A regional layer can read a basic file (the NAP colouring
                # reads the DEM): its style beside it under its own name.
                style_path = (
                    os.path.splitext(path)[0]
                    + "_"
                    + re.sub(r"[^0-9A-Za-z]+", "_", source.name())
                    .strip("_")
                    .lower()
                    + ".qml"
                )
            # Without the custom properties: they hold the plugin's markers,
            # which would make the plugin treat these files as its own.
            source.saveNamedStyle(
                style_path, categories=_style_without_custom_properties()
            )
            if source.type() == Qgis.LayerType.Vector:
                layer = QgsVectorLayer(path, source.name(), "ogr")
            else:
                layer = QgsRasterLayer(path, source.name())
            if not layer.isValid():
                continue
            layer.loadNamedStyle(style_path)
            for key in (
                "qlae/package_path",
                "qlae/session_managed",
                "qlae/permanent",
            ):
                layer.removeCustomProperty(key)
            project.addMapLayer(layer, False)
            # The same sub groups as the analysis group (地形, データ).
            target = group
            if sub:
                target = sub_groups.get(sub)
                if target is None:
                    target = sub_groups[sub] = group.addGroup(sub)
            node = target.addLayer(layer)
            # The regional analysis's layers come out inactive.
            node.setItemVisibilityChecked(
                visible and not parent_is_regional.get(source.id())
            )
            node.setExpanded(False)
            count += 1
        group.setExpanded(True)
        preview_crs = self.previewCanvas.mapSettings().destinationCrs()
        geopdf_dem = None
        # Only analyses that have it in their ZIP (made with this version).
        geopdf_member = (manifest.get("outputs") or {}).get("dem_geopdf")
        if geopdf_member and written.get(geopdf_member):
            try:
                geopdf_dem = _fit_geopdf_dem(
                    written[geopdf_member],
                    preview_crs,
                    self.previewCanvas.extent(),
                )
            except (RuntimeError, OSError) as error:
                QgsMessageLog.logMessage(
                    "The DEM for the GeoPDF could not be written: {}".format(
                        error
                    ),
                    PLUGIN_NAME,
                    Qgis.MessageLevel.Warning,
                )
        _write_layout_record(
            folder,
            {
                "analysis_name": name,
                "landscape": bool(self._previewLandscape),
                "extent": _rectangle_values(self.previewCanvas.extent()),
                "crs_wkt": preview_crs.toWkt(),
                "description": _layout_description(manifest),
                "credits": _layout_credits(
                    manifest, [], [], all_regional=True
                ),
                "summary": _safe_area_summary(package_path, manifest),
            },
        )
        self.resultEdit.setPlainText(
            (
                tr(
                    "Exported the layers again.",
                    "レイヤーを書き出し直しました。",
                )
                if rewritten
                else tr("Exported the layers.", "レイヤーを書き出しました。")
            )
            + "\n"
            + tr(
                "Place: {}\n"
                'The files of the analysis were written to this folder '
                'with their styles '
                '(.qml), and {} layer(s) were put in the layer panel '
                'group “{}”.\n'
                'These are ordinary layers: the plugin does not remove '
                'or replace them.',
                "場所：{}\n"
                "解析のファイルをスタイル（.qml）と一緒にこのフォルダに書き出し、"
                "{}個のレイヤーをレイヤーパネルのグループ「{}」に置きました。\n"
                "これらは普通のレイヤーで、プラグインは消したり入れ替えたりしません。",
            ).format(folder, count, name)
            + (
                "\n"
                + tr(
                    "{} is made over the GeoPDF's area with a margin added "
                    "(in the preview's CRS ({}), uncompressed).",
                    "{} は、GeoPDFの範囲に余白を加えた大きさで作成しています"
                    "（プレビューの座標系 {}、非圧縮）。",
                ).format(
                    os.path.basename(geopdf_dem),
                    preview_crs.authid() or preview_crs.description(),
                )
                if geopdf_dem
                else ""
            )
        )

    def _print_layout_layers(self):
        """Project layers behind the preview, top to bottom.

        (layers for the map, analysis layers for the legend)
        """
        project = QgsProject.instance()
        layers = []
        analysis = []
        # As the preview (_update_preview_layers): the same order (optional 1,
        # optional 2, overlay, analysis, base map), without the layers turned
        # off.
        overlay = _shown_in_layer_panel(self.overlayLayerCombo.currentLayer())
        base_map = _shown_in_layer_panel(self.baseMapCombo.currentLayer())
        for _key, combo in self._optional_layer_combos():
            layer = _shown_in_layer_panel(combo.currentLayer())
            if (
                layer is not None
                and layer is not overlay
                and layer is not base_map
                and layer not in layers
            ):
                layers.append(layer)
        if overlay is not None and overlay not in layers:
            layers.append(overlay)
        for layer_id in self.managementPanel.checkedLayerIds():
            layer = project.mapLayer(layer_id)
            if layer is not None and layer not in layers:
                layers.append(layer)
                # An analysis orthophoto is drawn as a base map is: no
                # legend.
                if not layer.customProperty(ORTHOPHOTO_PROPERTY):
                    analysis.append(layer)
        if base_map is not None and base_map not in layers:
            layers.append(base_map)
        return layers, analysis

    def _export_print_layout(self, *args):
        """Make a print layout of the analysis and open it in QGIS."""

        del args
        package_path = self._managementPackagePath
        if not package_path:
            return
        self._show_status(
            tr("Making the print layout...", "印刷レイアウトを作成します…")
        )
        try:
            manifest = packages.read_manifest(package_path)
        except packages.PackageError:
            manifest = {}
        name = self.managementPanel.analysisNameLabel.text() or manifest.get(
            "analysis_name", "QLAE"
        )
        layers, legend_layers = self._print_layout_layers()
        status = make_print_layout(
            self,
            self.iface,
            name=name,
            landscape=self._previewLandscape,
            layers=layers,
            legend_layers=legend_layers,
            extent=self.previewCanvas.extent(),
            crs=self.previewCanvas.mapSettings().destinationCrs(),
            description=_layout_description(manifest),
            credits=_layout_credits(
                manifest,
                layers,
                legend_layers,
                extent=self.previewCanvas.extent(),
                crs=self.previewCanvas.mapSettings().destinationCrs(),
            ),
            summary=_safe_area_summary(package_path, manifest),
            base_map=self.baseMapCombo.currentLayer(),
        )
        self._show_status(
            status
            or tr(
                "The print layout was not made.",
                "印刷レイアウトの作成を取り消しました。",
            )
        )

    def _next_layout_paper(self, *args):
        """Switch the print layout's page size in a loop (LAYOUT_PAPERS)."""

        del args
        paper = stored_layout_paper()
        paper = LAYOUT_PAPERS[
            (LAYOUT_PAPERS.index(paper) + 1) % len(LAYOUT_PAPERS)
        ]
        QgsSettings().setValue(LAYOUT_PAPER_KEY, paper)
        self._update_layout_button()
        # Pressing hid the tooltip: show it again with the new size.
        self.layoutPaperButton.showStickyToolTip()

    def _update_layout_button(self):
        paper = stored_layout_paper()
        self.exportLayoutButton.setText(
            tr("Print layout: {}", "印刷レイアウト：{}").format(paper)
        )
        self.layoutPaperButton.setToolTip(
            tr(
                "Switch the page size of the print layout: {}",
                "印刷レイアウトのページの大きさを切り替えます：{}",
            ).format(" → ".join(LAYOUT_PAPERS))
            + "\n"
            + tr(
                "Now {}. The text stays the same size: a larger page has a "
                "larger map and more room for the legend and the notes.",
                "いまは {} です。文字の大きさは同じなので、大きいページほど地図が"
                "大きくなり、凡例や説明の入る場所も増えます。",
            ).format(paper)
        )

    def _next_image_format(self, *args):
        """Switch the image format in a loop: PNG, JPG, TIF."""

        del args
        names = [item[0] for item in IMAGE_FORMATS]
        self._imageFormat = names[
            (names.index(self._imageFormat) + 1) % len(names)
        ]
        QgsSettings().setValue(IMAGE_FORMAT_KEY, self._imageFormat)
        self._update_image_button()
        # Pressing hid the tooltip: show it again with the new format.
        self.imageFormatButton.showStickyToolTip()

    def _update_image_button(self):
        self.exportImageButton.setText(
            tr("Image: {}", "画像出力：{}").format(self._imageFormat)
        )
        character = {
            "PNG": tr("PNG: no loss", "PNG：劣化なし"),
            "JPG": tr("JPG: small, with some loss", "JPG：小さいが劣化あり"),
            "TIF": tr("TIF: large, no loss", "TIF：大きいが劣化なし"),
        }[self._imageFormat]
        self.imageFormatButton.setToolTip(
            tr(
                "Switch the image format: PNG → JPG → TIF",
                "画像の形式を切り替えます：PNG → JPG → TIF",
            )
            + "\n"
            + character
        )

    def _export_image(self, *args):
        ('Save exactly what the preview shows as an image on the paper '
         'size.')

        del args
        if self._imageTask is not None:
            return
        self._show_status(tr("Exporting an image...", "画像を書き出します…"))
        cancelled = tr(
            "The image export was cancelled.",
            "画像の書き出しを取り消しました。",
        )
        if not self._confirm_wms_export():
            self._show_status(cancelled)
            return
        width_mm, height_mm = self._paper_size_mm()
        dpi = self.exportDpiCombo.dpi()
        pixels = round(width_mm / 25.4 * dpi) * round(height_mm / 25.4 * dpi)
        dpi = self._checked_export_dpi(
            self.exportDpiCombo,
            tr("Large image", "大きな画像"),
            tr(
                "{} at {} dpi makes an image of {:,} × {:,} pixels.",
                "{}・{} dpiでは{:,} × {:,}画素の画像になります。",
            ),
            # One image over about 2 GB (4 bytes a pixel): a stronger notice.
            very_large=pixels * 4 >= VERY_LARGE_IMAGE_BYTES,
        )
        if dpi is None:
            self._show_status(cancelled)
            return
        width_px = int(round(width_mm / 25.4 * dpi))
        height_px = int(round(height_mm / 25.4 * dpi))
        settings = QgsSettings()
        name = self.managementPanel.analysisNameLabel.text() or "preview"
        start_dir = settings.value(
            "qlae/image_dir", QgsProject.instance().absolutePath(), type=str
        )
        # The format chosen on the image button: the save dialog offers only
        # it.
        _name, file_filter, extension, file_format = next(
            item for item in IMAGE_FORMATS if item[0] == self._imageFormat
        )
        path, _chosen = QFileDialog.getSaveFileName(
            self,
            tr("Save image", "画像を保存"),
            os.path.join(
                start_dir or "",
                "{}_{}_{}dpi{}".format(
                    name, self._paper_name(), dpi, extension
                ),
            ),
            file_filter,
        )
        if not path:
            self._show_status(cancelled)
            return
        typed = os.path.splitext(path)[1].lower()
        if typed not in _IMAGE_EXTENSIONS[file_format]:
            path += extension
        settings.setValue("qlae/image_dir", os.path.dirname(path))
        self._start_image_task(path, file_format, dpi, width_px, height_px)

    def _start_image_task(self, path, file_format, dpi, width_px, height_px):
        from qgis.core import (
            QgsApplication,
            QgsMapRendererTask,
            QgsMapSettings,
        )

        source_settings = self.previewCanvas.mapSettings()
        # Copies, so the task keeps drawing even if the preview changes; made
        # with the temporary changes in them.
        self._begin_export()
        try:
            self._imageTaskLayers = [
                layer.clone() for layer in self._previewSourceLayers
            ]
        finally:
            self._end_export()
        settings = QgsMapSettings()
        settings.setLayers(self._imageTaskLayers)
        settings.setDestinationCrs(source_settings.destinationCrs())
        settings.setTransformContext(source_settings.transformContext())
        settings.setFlags(source_settings.flags())
        settings.setBackgroundColor(QColor("white"))
        settings.setOutputSize(QSize(width_px, height_px))
        settings.setOutputDpi(dpi)
        settings.setExtent(self.previewCanvas.extent())
        crs_wkt = source_settings.destinationCrs().toWkt()
        task = QgsMapRendererTask(settings, path, file_format)
        task.setSaveWorldFile(True)
        task.taskCompleted.connect(
            lambda: self._image_task_finished(path, crs_wkt, True)
        )
        task.taskTerminated.connect(
            lambda: self._image_task_finished(path, crs_wkt, False)
        )
        self._imageTask = task
        self.exportImageButton.setEnabled(False)
        self.imageFormatButton.setEnabled(False)
        self.resultEdit.setPlainText(
            tr(
                "Making the image ({}, {} dpi, {:,} × {:,} pixels)...",
                "画像を作成しています（{}・{} dpi・{:,} × {:,}画素）…",
            ).format(self._paper_name(), dpi, width_px, height_px)
        )
        QgsApplication.taskManager().addTask(task)

    def _image_task_finished(self, path, crs_wkt, ok):
        self._imageTask = None
        layers, self._imageTaskLayers = self._imageTaskLayers, []
        for layer in layers:
            layer.deleteLater()
        if sip.isdeleted(self):
            return
        self.exportImageButton.setEnabled(True)
        self.imageFormatButton.setEnabled(True)
        if ok:
            _write_image_crs(path, crs_wkt)
            self.resultEdit.setPlainText(
                tr("Image saved: {}", "画像を保存しました：{}").format(path)
            )
        else:
            self.resultEdit.setPlainText(
                tr(
                    "The image could not be made: {}",
                    "画像を作成できませんでした：{}",
                ).format(path)
            )

    def _toggle_preview_orientation(self):
        self._set_preview_orientation(not self._previewLandscape)
        if not self._in_management():
            self._store_preview_orientation()

    def _store_preview_orientation(self):
        """The input (profile) screen's orientation is kept in the project.
        Analysis management takes its orientation from the analysis."""
        project = QgsProject.instance()
        value = "landscape" if self._previewLandscape else "portrait"
        stored, ok = project.readEntry(
            _PROJECT_SCOPE, _PREVIEW_ORIENTATION_KEY, ""
        )
        if not ok or stored != value:
            project.writeEntry(_PROJECT_SCOPE, _PREVIEW_ORIENTATION_KEY, value)

    def _stored_preview_landscape(self):
        """True/False from the project, or None when nothing was stored."""

        value, ok = QgsProject.instance().readEntry(
            _PROJECT_SCOPE, _PREVIEW_ORIENTATION_KEY, ""
        )
        return (
            (value == "landscape")
            if ok and value in ("landscape", "portrait")
            else None
        )

    def _set_preview_orientation(self, landscape, adjust_window=True):
        landscape = bool(landscape)
        if self._previewLandscape == landscape:
            self._update_preview_orientation_button()
            return

        if self.isVisible():
            self._begin_window_interaction()
        self._previewLandscape = landscape
        self.previewFrame.setLandscape(landscape)
        self._update_preview_orientation_button()

        blocked_window_states = (
            Qt.WindowState.WindowMinimized
            | Qt.WindowState.WindowMaximized
            | Qt.WindowState.WindowFullScreen
        )
        if (
            adjust_window
            and self.isVisible()
            and not (self.windowState() & blocked_window_states)
        ):
            _frame_height, _preview_width, required_width = (
                self._a_series_dimensions_for_height(self.height())
            )
            target_width = min(required_width, self._available_screen_width())
            # Lower this first when switching landscape -> portrait; otherwise
            # the former landscape minimum prevents the window from shrinking.
            self.setMinimumWidth(target_width)
            self._adjustingWindowWidth = True
            try:
                self.resize(target_width, self.height())
                self._keep_window_within_available_screen()
            finally:
                self._adjustingWindowWidth = False
        self._aSeriesLayoutTimer.stop()
        self._apply_a_series_layout()

    def _update_preview_orientation_button(self):
        if not hasattr(self, "previewOrientationButton"):
            return
        if self._previewLandscape:
            self.previewOrientationButton.setText("A↔")
            self.previewOrientationButton.setToolTip(
                tr(
                    "Switch the preview to portrait A-series.",
                    "プレビューをA規格縦へ切り替えます。",
                )
            )
        else:
            self.previewOrientationButton.setText("A↕")
            self.previewOrientationButton.setToolTip(
                tr(
                    "Switch the preview to landscape A-series.",
                    "プレビューをA規格横へ切り替えます。",
                )
            )

    def _available_screen_width(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return self.width()
        return screen.availableGeometry().width()

    def _preview_panel_width_for_frame(self, frame_width):
        """Translate an A-frame width to the outer left-column width."""

        # QGroupBox adds style-dependent space outside its layout margins.
        # Measure the complete current difference instead of assuming a theme.
        return frame_width + self._preview_panel_chrome_width()

    def _required_window_width(self, preview_panel_width):
        """Return the stable normal-window width needed by both columns."""

        return self._window_width_for_columns(
            preview_panel_width, self.controlPanel.minimumWidth()
        )

    def _window_width_for_columns(self, preview_panel_width, control_width):
        margins = self.layout().contentsMargins()
        return (
            margins.left()
            + margins.right()
            + preview_panel_width
            + self.columnsSplitter.handleWidth()
            + control_width
        )

    def _apply_startup_window_width(self):
        """Reserve the right panel, then add the height-derived A width."""

        self._set_hidden_child_geometry()
        # Capture this before setFixedWidth() changes the widget's own minimum.
        self._previewPanelMinimumWidth = (
            self.previewPanel.minimumSizeHint().width()
        )
        self._previewVerticalChrome = max(
            0, self.height() - self.previewFrame.height()
        )
        _frame_height, preview_width, target_width = (
            self._a_series_dimensions_for_height(self.height())
        )
        self.setMinimumWidth(target_width)
        self.resize(target_width, self.height())
        self.previewPanel.setFixedWidth(preview_width)
        self._set_hidden_child_geometry()
        self.columnsSplitter.setSizes(
            [preview_width, self.controlPanel.minimumWidth()]
        )

    def _queue_a_series_layout(self):
        # The frame's final height is authoritative. Coalescing avoids a
        # recursive resize while QSplitter settles its child geometries.
        if not self._windowInteractionTimer.isActive():
            self._aSeriesLayoutTimer.start()

    def _queue_preview_extent_restore(self, extent):
        """Keep the geographic preview extent fixed while its frame resizes."""

        if (
            not self._previewInitialized
            or self._pendingPreviewView is not None
            or extent.isEmpty()
        ):
            return
        if self._resizePreviewExtent is None:
            stable_extent = self._stablePreviewExtent
            self._resizePreviewExtent = QgsRectangle(
                stable_extent if stable_extent is not None else extent
            )
        # Coalesce resize corrections. During a window move/resize the canvas
        # remains frozen on its last complete image and is rendered once when
        # the interaction timer finishes.
        self._previewResizeTimer.start()

    def _restore_resized_preview_extent(self, final=False):
        extent = self._resizePreviewExtent
        if extent is None:
            return
        if self._in_management():
            self._fit_preview_to_management_extent()
            if final:
                self._resizePreviewExtent = None
            return
        if self._previewAtLimit:
            # At the zoom-out limit the sheet's new shape has its own limit
            # (portrait or landscape): drawn again there.
            self._show_zoom_out_limit()
            self._update_preview_status()
            if final:
                self._resizePreviewExtent = None
            return
        self._sync_paper_magnification()
        self._set_preview_extent(extent)
        self.previewCanvas.refresh()
        self._update_preview_status()
        if final:
            self._resizePreviewExtent = None
            # The width changed (orientation, window): so did the limit.
            self._queue_zoom_out_limit()

    def _preview_zoom_out_limit(self):
        """(map units per pixel, centre) at which the whole earth fills the
        preview, or None.

        One limit for every layer: the whole earth as tile maps draw it (the
        Web Mercator world) put into the preview's CRS. The preview stops
        where its width or its height, whichever comes first, is filled (so
        no blank band is left, in portrait or landscape), and at the limit
        it stays on the earth's centre. A fixed earth width (the equator)
        did not do: in a CRS such as a plane rectangular zone the world
        comes out narrower, and the map sat small in the middle of the sheet.
        """

        canvas = self.previewCanvas
        crs = canvas.mapSettings().destinationCrs()
        viewport = canvas.viewport()
        if not crs.isValid() or viewport.width() <= 0:
            return None
        try:
            world = QgsCoordinateTransform(
                QgsCoordinateReferenceSystem("EPSG:3857"),
                crs,
                QgsProject.instance().transformContext(),
            ).transformBoundingBox(QgsRectangle(*WEB_MERCATOR_WORLD))
        except QgsCsException:
            return None
        if world.isEmpty() or not world.isFinite() or viewport.height() <= 0:
            return None
        return (
            min(
                world.width() / viewport.width(),
                world.height() / viewport.height(),
            ),
            world.center(),
        )

    def _at_zoom_out_limit(self):
        ("Whether the preview shows the whole earth's width (held in "
         'place).')

        found = self._preview_zoom_out_limit()
        viewport = self.previewCanvas.viewport()
        if found is None or viewport.width() <= 0 or found[1] is None:
            return False
        return (
            self.previewCanvas.extent().width() / viewport.width()
            >= found[0] * 0.999
        )

    def _queue_zoom_out_limit(self, *args):
        del args
        self._zoomOutTimer.start()

    def _apply_zoom_out_limit(self):
        """At or past the limit: the whole earth filling the sheet, held.

        Zoomed out past the limit, the preview goes back to it; at the limit
        it cannot be moved (see _preview_zoom_out_limit) and further
        zooming out is not taken at all (eventFilter), so nothing is drawn
        again for it.
        """

        if (
            not self._previewInitialized
            or self._pendingPreviewView is not None
            or self._resizePreviewExtent is not None
            or self._in_management()
        ):
            return
        found = self._preview_zoom_out_limit()
        canvas = self.previewCanvas
        extent = canvas.extent()
        viewport = canvas.viewport()
        if found is None or extent.isEmpty() or viewport.width() <= 0:
            self._previewAtLimit = False
            return
        limit, held = found
        if extent.width() / viewport.width() < limit * 0.999:
            self._previewAtLimit = False
            return
        if (
            extent.width() / viewport.width() <= limit * 1.001
            and abs(extent.center().x() - held.x()) <= limit
            and abs(extent.center().y() - held.y()) <= limit
        ):
            self._previewAtLimit = True  # at the limit and in place
            return
        self._show_zoom_out_limit()

    def _show_zoom_out_limit(self):
        ('The preview at the limit: the whole earth filling it, on its '
         'centre.')

        found = self._preview_zoom_out_limit()
        viewport = self.previewCanvas.viewport()
        if found is None:
            self._previewAtLimit = False
            return
        limit, centre = found
        half_width = limit * viewport.width() / 2.0
        half_height = limit * viewport.height() / 2.0
        self._sync_paper_magnification()
        self._set_preview_extent(
            QgsRectangle(
                centre.x() - half_width,
                centre.y() - half_height,
                centre.x() + half_width,
                centre.y() + half_height,
            )
        )
        self._previewAtLimit = True
        self.previewCanvas.refresh()

    def _near_preview_centre(self, position, reach=None):
        ('Whether a viewport position is within reach (default: the snap) '
         'of the centre.')

        viewport = self.previewCanvas.viewport()
        return math.hypot(
            position.x() - viewport.width() / 2.0,
            position.y() - viewport.height() / 2.0,
        ) <= (PREVIEW_CENTRE_SNAP_PX if reach is None else reach)

    def _centre_snap_event(self, event):
        """The centre snap.

        A red cross appears at the mouse within PREVIEW_CENTRE_CROSS_PX of
        the preview's centre and, within PREVIEW_CENTRE_SNAP_PX, jumps to the
        centre and stays there; the wheel then zooms about the centre itself,
        so the sheet's centre and guides keep their place. Elsewhere the
        wheel zooms
        about the mouse as usual. Not while dragging or selecting polygons.

        Returns True when the event was handled here.
        """

        kind = event.type()
        canvas = self.previewCanvas
        if self.mapExtentAreaRadio.isChecked():
            # With the preview extent the subject is framed freely in the
            # 3/5 guide; the snap is for the polygon's balance on the sheet.
            self._snapMarker.hide()
            return False
        if kind == QEvent.Type.MouseMove:
            if event.buttons() or canvas.mapTool() is not self.previewPanTool:
                self._snapMarker.hide()
                return False
            position = (
                event.position() if hasattr(event, "position") else event.pos()
            )
            self._place_snap_marker(position)
            return False
        if kind in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress):
            self._snapMarker.hide()
            return False
        if kind != QEvent.Type.Wheel:
            return False
        position = (
            event.position() if hasattr(event, "position") else event.pos()
        )
        if not self._near_preview_centre(position):
            return False
        delta = event.angleDelta().y()
        if not delta:
            return True
        # The zoom step as QGIS's own wheel zoom (QgsMapCanvas::wheelEvent).
        settings = QgsSettings()
        factor = settings.value("qgis/zoom_factor", 2.0, type=float)
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            factor = 1.0 + (factor - 1.0) / 20.0
        factor = 1.0 + (factor - 1.0) / 120.0 * abs(delta)
        zoom_in = delta > 0
        if settings.value("qgis/reverse_wheel_zoom", False, type=bool):
            zoom_in = not zoom_in
        canvas.zoomByFactor(1.0 / factor if zoom_in else factor)
        self._place_snap_marker(position)
        return True

    def _place_snap_marker(self, position):
        """The red cross at the mouse near the centre, or at the centre when
        within the snap; hidden farther away."""

        canvas = self.previewCanvas
        if not self._near_preview_centre(position, PREVIEW_CENTRE_CROSS_PX):
            self._snapMarker.hide()
            return
        if self._near_preview_centre(position):
            point = canvas.center()
        else:
            point = canvas.getCoordinateTransform().toMapCoordinates(
                int(position.x()), int(position.y())
            )
        self._snapMarker.setCenter(point)
        self._snapMarker.show()

    def _zooms_out(self, event):
        """Whether a wheel or key event would zoom the preview out."""

        kind = event.type()
        if kind == QEvent.Type.Wheel:
            delta = event.angleDelta().y()
            if QgsSettings().value(
                "qgis/reverse_wheel_zoom", False, type=bool
            ):
                delta = -delta
            return delta < 0
        if kind == QEvent.Type.KeyPress:
            return event.key() in (Qt.Key.Key_Minus, Qt.Key.Key_PageDown)
        return False

    def _preview_extent_changed(self):
        """Remember user navigation, but not canvas-resize corrections."""

        if (
            not self._previewInitialized
            or self._pendingPreviewView is not None
            or self._resizePreviewExtent is not None
            or self._in_management()
        ):
            return
        extent = self.previewCanvas.extent()
        if not extent.isEmpty():
            self._stablePreviewExtent = QgsRectangle(extent)

    def _build_profile_box(self):
        section = QWidget(self)
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(0, 0, 0, 0)
        section_layout.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        profile_title = QLabel(tr("Region", "地域"), section)
        title_font = profile_title.font()
        title_font.setBold(True)
        profile_title.setFont(title_font)
        self.restoreWindowButton = QPushButton(
            tr("Exit full screen", "全画面を終了"), section
        )
        self.restoreWindowButton.setIcon(
            self.style().standardIcon(
                QStyle.StandardPixmap.SP_TitleBarNormalButton
            )
        )
        self.restoreWindowButton.setVisible(False)
        self.restoreWindowButton.clicked.connect(self._restore_normal_window)
        header.addWidget(profile_title)
        header.addStretch(1)
        header.addWidget(self.restoreWindowButton)
        section_layout.addLayout(header)

        box = QGroupBox(section)
        form = QFormLayout(box)

        # Filled by _update_region_label when the preview or the source
        # changes.
        self.profileLabel = QLabel("—")
        # Long region names wrap rather than widen the panel.
        self.profileLabel.setWordWrap(True)
        self.profileLabel.setToolTip(
            tr(
                'Country and region of the chosen DEM source; for other '
                'sources, '
                'the country at the preview centre from the world map in '
                'QGIS. '
                "Then the preview centre (WGS84).",
                "選んでいる取得元の国と地域です。それ以外の取得元では、QGISの世界地図による"
                "プレビュー中心の国です。続けてプレビュー中心の緯度経度（WGS84）です。",
            )
        )
        # The area the preview shows, at the right of the region's line
        # (made with the preview: previewStatusLabel).
        region_row = QWidget(box)
        region_layout = QHBoxLayout(region_row)
        region_layout.setContentsMargins(0, 0, 0, 0)
        region_layout.addWidget(self.profileLabel, 1)
        region_layout.addWidget(
            self.previewStatusLabel, 0, Qt.AlignmentFlag.AlignTop
        )
        form.addRow(region_row)
        # Advanced settings: an icon outside the box, at its right.
        box_row = QHBoxLayout()
        box_row.setContentsMargins(0, 0, 0, 0)
        box_row.addWidget(box, 1)
        box_row.addSpacing(8)
        self.advancedButton = QToolButton(section)
        self.advancedButton.setIcon(
            QgsApplication.getThemeIcon("/mActionOptions.svg")
        )
        self.advancedButton.setAutoRaise(True)
        self.advancedButton.setToolTip(
            tr(
                ('Advanced settings: where the fetched DEM tiles are kept '
                 'for reuse.'),
                "詳細設定：取得したDEMのタイルの保存場所",
            )
        )
        self.advancedButton.clicked.connect(self._open_advanced_settings)
        box_row.addWidget(self.advancedButton)
        section_layout.addLayout(box_row)
        return section

    def _open_advanced_settings(self, *args):
        del args
        if AdvancedSettingsDialog(self).exec():
            # Refresh the QLAE folder's label and enabled state.
            self._refresh_dem_source_availability()

    def _build_area_box(self):
        box = QGroupBox(tr("1. Area", "1. 範囲"))
        form = QFormLayout(box)

        area_mode_row = QWidget(box)
        area_mode_layout = QHBoxLayout(area_mode_row)
        area_mode_layout.setContentsMargins(0, 0, 0, 0)
        area_mode_layout.setSpacing(12)
        self.polygonAreaRadio = QRadioButton(
            tr("Polygon layer", "ポリゴンレイヤー"), area_mode_row
        )
        self.polygonAreaRadio.setToolTip(
            tr(
                'Analyses the polygons. The preview is the sheet of the '
                'exports; '
                'the lines cutting it into four show the balance of the '
                'polygons '
                "on the sheet.",
                "ポリゴンの範囲を解析します。プレビューがそのまま書き出しの紙になります。"
                "4分割の線は、紙の中でのポリゴンの釣り合いを見るための目安です。",
            )
        )
        self.mapExtentAreaRadio = QRadioButton(
            tr("Use preview map extent", "画面の範囲を使用"), area_mode_row
        )
        self.mapExtentAreaRadio.setToolTip(
            tr(
                "Uses the full visible preview extent. The grey central 3/5 "
                'frame is a guide for fitting the subject and its '
                'surroundings '
                "in the analysis.",
                "プレビューに見えている全範囲を使用します。中央3/5の灰色枠は、"
                "解析する対象と周辺の収まりを見るための目安です。",
            )
        )
        self.areaModeButtonGroup = QButtonGroup(box)
        self.areaModeButtonGroup.setExclusive(True)
        self.areaModeButtonGroup.addButton(self.polygonAreaRadio)
        self.areaModeButtonGroup.addButton(self.mapExtentAreaRadio)
        # The preview extent by default.
        self.mapExtentAreaRadio.setChecked(True)
        area_mode_layout.addWidget(self.mapExtentAreaRadio)
        area_mode_layout.addWidget(self.polygonAreaRadio)
        area_mode_layout.addStretch(1)
        form.addRow(tr("Area source", "範囲指定"), area_mode_row)

        self.aoiLayerCombo = LayerTreeOrderComboBox(box)
        self.aoiLayerCombo.setAllowEmptyLayer(True)
        form.addRow(
            tr("Polygon layer", "ポリゴンレイヤー"), self.aoiLayerCombo
        )

        self.selectedOnlyCheck = QCheckBox(
            tr(
                "Use selected polygon features only",
                "選択したポリゴン地物のみを使用",
            )
        )
        self.selectedOnlyCheck.setChecked(True)
        self.selectedOnlyCheck.setToolTip(
            tr(
                "On: the selected polygons. Off: the polygons in the preview, "
                "cut to the preview (the selection is cleared).",
                "オン：選択したポリゴン。オフ：プレビューに入っているポリゴンを、"
                "プレビューの範囲で切り取って使います（選択は解除します）。",
            )
        )
        form.addRow("", self.selectedOnlyCheck)
        return box

    def _build_data_box(self):
        box = QGroupBox(tr("2. DEM", "2. DEM"))
        form = QFormLayout(box)

        # One combo grouped by provider. Regional sources stay listed but are
        # disabled while the preview is outside their region, so the choice
        # does not jump when the map moves.
        self.demSourceCombo = GroupedSourceComboBox(box)
        self.demSourceCombo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.demSourceCombo.setMinimumContentsLength(14)
        model = QStandardItemModel(self.demSourceCombo)
        # The plugin's text size, bold. Not the combo's font: the section is
        # built before it is in the window, so that would be QGIS's size,
        # written into the items for good.
        header_font = plugin_font()
        header_font.setBold(True)
        for group_label, region, items in dem_sources.GROUPS:
            header = QStandardItem(tr(*group_label))
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setFont(header_font)
            model.appendRow(header)
            for key, label in items:
                item = QStandardItem("    " + tr(*label))
                item.setData(key, Qt.ItemDataRole.UserRole)
                item.setData(tr(*label), _DEM_LABEL_ROLE)
                model.appendRow(item)
        self.demSourceCombo.setModel(model)
        self.demSourceCombo.setPlaceholderText(
            tr("Choose a source", "取得元を選んでください")
        )
        # Start in browse mode so published regional coverage is visible
        # before the user commits to a DEM source.
        self._set_dem_source(None)
        self.demSourceCombo.popupAboutToShow.connect(
            self._refresh_dem_source_availability
        )
        form.addRow(tr("Source", "取得元"), self.demSourceCombo)

        # A local DEM is chosen from a directory, checked, and not added to
        # the project.
        self._localDemPath = ""
        self._localDemInfo = None
        self._localDemDirectory = ""
        self.localDemRow = QWidget(box)
        local_layout = QHBoxLayout(self.localDemRow)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(4)
        self.localDemCombo = LocalDemComboBox(self.localDemRow)
        self.localDemCombo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.localDemCombo.setMinimumContentsLength(14)
        self.localDemCombo.setPlaceholderText(
            tr("Choose a folder", "フォルダを選択")
        )
        self.localDemBrowseButton = QToolButton(self.localDemRow)
        self.localDemBrowseButton.setText("…")
        self.localDemBrowseButton.setToolTip(
            tr("Choose a local DEM folder.", "ローカルDEMのフォルダを選びます。")
        )
        # Right of "…": fit the preview to the local DEM again (its first
        # view), e.g. after zooming far out.
        self.localDemFitButton = QToolButton(self.localDemRow)
        self.localDemFitButton.setIcon(
            QgsApplication.getThemeIcon("/mActionRefresh.svg")
        )
        self.localDemFitButton.setToolTip(
            tr(
                "Fit the preview to the local DEM again.",
                "プレビューをローカルDEMの範囲に合わせ直します。",
            )
        )
        self.localDemFitButton.setEnabled(False)
        self.localDemFitButton.clicked.connect(
            self._refit_preview_to_local_dem
        )
        local_layout.addWidget(self.localDemCombo, 1)
        local_layout.addWidget(self.localDemBrowseButton)
        local_layout.addWidget(self.localDemFitButton)
        # The same row for the QLAE folder: which source's kept tiles to use.
        self.keptSourceCombo = QComboBox(self.localDemRow)
        self.keptSourceCombo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.keptSourceCombo.setMinimumContentsLength(14)
        self.keptSourceCombo.setVisible(False)
        self.keptSourceCombo.currentIndexChanged.connect(
            self._kept_source_changed
        )
        local_layout.addWidget(self.keptSourceCombo, 1)
        self.localDemLabel = QLabel(tr("File", "ファイル"), box)
        form.addRow(self.localDemLabel, self.localDemRow)
        # Keep the row's space while hidden so the section does not change
        # height when switching between local and fetched sources.
        for widget in (self.localDemLabel, self.localDemRow):
            policy = widget.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            widget.setSizePolicy(policy)

        self.demSourceNote = QLabel(box)
        self.demSourceNote.setWordWrap(True)
        self.demSourceNote.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        # In the field column, so its lines start at the source combo's left
        # edge; three lines high (set from the font in _apply_font_sizes).
        # Its label says what the lines are (an empty label left a gap that
        # read as a stray indent). In Japanese 解説： is three characters
        # like 取得元 above it, and its colon leads into the lines after it.
        form.addRow(tr("Note", "解説："), self.demSourceNote)

        self._demAvailabilityTimer = QTimer(self)
        self._demAvailabilityTimer.setSingleShot(True)
        self._demAvailabilityTimer.setInterval(300)
        self._demAvailabilityTimer.timeout.connect(
            self._refresh_dem_source_availability
        )
        # Availability refresh also redraws the coverage after the preview
        # moves; do not polygonize it twice on every pan or zoom.
        self._demAvailabilityTimer.timeout.connect(
            self._update_regional_option
        )
        # Header colours from the start (refreshed when the preview moves).
        self._refresh_dem_source_availability()
        return box

    def _dem_source_key(self):
        return self.demSourceCombo.currentData(Qt.ItemDataRole.UserRole)

    def _set_dem_source(self, key):
        if not key:
            # No source (cleared when the preview left its region).
            self.demSourceCombo.setCurrentIndex(-1)
            return
        index = self.demSourceCombo.findData(key, Qt.ItemDataRole.UserRole)
        if index >= 0:
            self.demSourceCombo.setCurrentIndex(index)

    def _preview_in_japan(self):
        """Whether the preview comes near Japan (QGIS's world map)."""
        bbox84 = self._preview_bbox84()
        return (
            bbox84 is not None
            and world_country.touches_country("JP", bbox84) is True
        )

    def _preview_bbox84(self):
        extent = self.previewCanvas.extent()
        crs = self.previewCanvas.mapSettings().destinationCrs()
        if extent.isEmpty() or not crs.isValid():
            return None
        try:
            box = QgsCoordinateTransform(
                crs,
                QgsCoordinateReferenceSystem("EPSG:4326"),
                QgsProject.instance().transformContext(),
            ).transformBoundingBox(extent)
        except QgsCsException:
            return None
        return (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum())

    def _preview_center84(self):
        """The preview centre as WGS84 (lon, lat), or None."""

        canvas = getattr(self, "previewCanvas", None)
        if canvas is None or canvas.extent().isEmpty():
            return None
        crs = canvas.mapSettings().destinationCrs()
        if not crs.isValid():
            return None
        try:
            point = QgsCoordinateTransform(
                crs,
                QgsCoordinateReferenceSystem("EPSG:4326"),
                QgsProject.instance().transformContext(),
            ).transform(canvas.extent().center())
        except QgsCsException:
            return None
        return (point.x(), point.y())

    def _update_region_label(self):
        """Region and preview centre at the top of the window.

        A regional network source gives its own region. Otherwise (local DEM,
        Terrarium, no source) the country at the preview centre comes from
        the world map in QGIS: under the plugin's name for countries with a
        regional source, else under the world map's English name.
        """

        label = getattr(self, "profileLabel", None)
        if label is None:
            return
        centre = self._preview_center84()
        country, region = dem_sources.source_region(
            self._effective_source_key()
        ) or (None, None)
        if country is None and centre is not None:
            found = world_country.country_at(*centre)
            if found is not None:
                code, english = found
                country = dem_sources.COUNTRY_NAMES.get(
                    code, (english, english)
                )
        # Country - region : latitude, longitude
        place = " - ".join(
            tr(*name) for name in (country, region) if name is not None
        )
        parts = [
            text
            for text in (
                place,
                world_country.lat_lon_text(*centre)
                if centre is not None
                else "",
            )
            if text
        ]
        label.setText(tr(": ", " ： ").join(parts) or "—")

    def _refresh_dem_source_availability(self, *args):
        """Show only the regional sources the preview overlaps.

        Sources that cannot be used here are left out of the list (and stay
        disabled, so the wheel or keys cannot pick them); a group header is
        left out when none of its sources can be used. When the preview
        leaves the chosen source's region, the choice is cleared and not
        brought back on return. A source in its region that this QGIS cannot
        read (LINZ without LERC) stays chosen, greyed, with its reason.
        """

        del args
        bbox84 = self._preview_bbox84()
        model = self.demSourceCombo.model()
        lerc = remote_dem.gdal_has_lerc()
        has_kept_folder = bool(dem_store.chosen_folder())
        # Group headers can never be chosen, so they are drawn as disabled.
        # Give them the normal text colour unless none of their sources can
        # be used here; then they stay grey with their sources.
        headers = []
        hidden_rows = []
        outside_rows = set()
        # A region box can reach into neighbouring countries (France's covers
        # western Germany), so the country's shape in QGIS's world map is
        # checked too: once per country in each refresh.
        near_country = {}
        for row in range(model.rowCount()):
            item = model.item(row)
            key = item.data(Qt.ItemDataRole.UserRole)
            if not key:
                headers.append([item, False])
                continue
            available = dem_sources.overlaps(
                dem_sources.region_for(key), bbox84
            )
            code = dem_sources.country_for(key)
            if available and code and bbox84 is not None:
                if code not in near_country:
                    near_country[code] = world_country.touches_country(
                        code, bbox84
                    )
                available = near_country[code] is not False
            if available and key in coverage.KEYS:
                covered = self._coverageView.meets_preview(
                    key, self.previewCanvas
                )
                available = covered is True
            tooltip = ""
            if key == "qlae_folder" and not has_kept_folder:
                available = False
                outside_rows.add(row)
                item.setText(
                    "    " + tr(
                        "QLAE folder not set", "QLAEフォルダ未設定"
                    )
                )
                tooltip = tr(
                    "Choose a storage folder using the Advanced settings "
                    "icon to the right of Region.",
                    "「地域」欄の右側にある詳細設定アイコンから"
                    "保存場所を選んでください。",
                )
            elif key == "qlae_folder":
                item.setText("    " + item.data(_DEM_LABEL_ROLE))
            elif not available:
                outside_rows.add(row)
                tooltip = tr(
                    "The preview is outside this source's area.",
                    "プレビューが提供範囲の外です。",
                )
            elif key == "linz_dem" and not lerc:
                available = False
                tooltip = tr(
                    "This QGIS cannot read LINZ data\n(no LERC support).",
                    "このQGISはLINZのデータを読めません。\n（LERCに未対応）",
                )
            flags = Qt.ItemFlag.ItemIsSelectable
            if available:
                flags |= Qt.ItemFlag.ItemIsEnabled
                if headers:
                    headers[-1][1] = True
            item.setFlags(flags)
            item.setToolTip(tooltip)
            hidden_rows.append((
                row,
                not available and not (
                    key == "qlae_folder" and not has_kept_folder
                ),
            ))
        text_brush = QBrush(self.palette().color(QPalette.ColorRole.Text))
        for header, any_available in headers:
            header.setData(
                text_brush if any_available else None,
                Qt.ItemDataRole.ForegroundRole,
            )
            hidden_rows.append((header.row(), not any_available))
        if self.demSourceCombo.currentIndex() in outside_rows:
            self.demSourceCombo.setCurrentIndex(-1)
        view = self.demSourceCombo.view()
        if hasattr(view, "setRowHidden"):
            current = self.demSourceCombo.currentIndex()
            for row, hidden in hidden_rows:
                # A chosen source that cannot be read here (LERC) stays
                # listed so the combo can show it with its reason.
                view.setRowHidden(row, hidden and row != current)
        self._dem_source_changed()

    def _build_run_box(self):
        box = QGroupBox(tr("4. Run", "4. 実行"))
        layout = QVBoxLayout(box)
        self.runButton = QPushButton(tr("Run", "実行"), box)
        self.runButton.setObjectName("qlaeRunButton")
        self.runButton.setDefault(True)
        self._style_run_button(running=False)
        layout.addWidget(self.runButton)
        return box

    def _style_run_button(self, running):
        ('Blue Run, red Stop, white bold text; grey while it cannot be '
         'pressed.')

        base, hover, pressed = (
            ("#c0392b", "#a5281c", "#8e2217")
            if running
            else ("#2b6cb0", "#245a93", "#1e4c7d")
        )
        self.runButton.setStyleSheet(
            "QPushButton#qlaeRunButton {"
            "background-color: %s; color: white; font-weight: bold; %s"
            "border: 1px solid %s; border-radius: 3px; padding: 4px 12px;}"
            "QPushButton#qlaeRunButton:hover {background-color: %s;}"
            "QPushButton#qlaeRunButton:pressed {background-color: %s;}"
            "QPushButton#qlaeRunButton:disabled {background-color: #9aa5b1;"
            "border-color: #9aa5b1; color: white;}"
            % (base, PLUGIN_SIZE_RULE, pressed, hover, pressed)
        )

    def _build_analysis_box(self):
        box = QGroupBox(tr("3. Analysis", "3. 解析"))
        outer = QHBoxLayout(box)
        layout = QVBoxLayout()
        outer.addLayout(layout)
        self.hillshadeCheck = QCheckBox(tr("Hillshade", "陰影起伏"), box)
        self.slopeCheck = QCheckBox(tr("Slope", "傾斜"), box)
        self.csMapCheck = QCheckBox(tr("CS Map", "CS立体図"), box)
        self.contoursCheck = QCheckBox(tr("Contours", "等高線"), box)
        self.contoursCheck.setToolTip(
            tr(
                "Smoothed contours every 10 m (thicker every 20 m and 100 m), "
                "styled like the GSI basic-map contours.",
                "滑らかにした等高線です（10 m間隔、20 m・100 mごとに太く）。"
                "見た目は基盤地図情報の等高線に合わせています。",
            )
        )
        for control in (
            self.hillshadeCheck,
            self.slopeCheck,
            self.csMapCheck,
            self.contoursCheck,
        ):
            control.setChecked(True)
            layout.addWidget(control)
        self.slopeCheck.setToolTip(
            tr(
                "Slope in degrees, coloured in classes of 5° from 20° to 45°.",
                "傾斜（度）です。20°から45°まで5°ごとに色分けします。",
            )
        )
        # Only with "Use preview map extent"; off by default. GRASS r.watershed
        # where QGIS has it, numpy otherwise (terrain/watershed.py).
        self.watershedCheck = QCheckBox(tr("Catchment map", "流域範囲図"), box)
        self.watershedCheck.setChecked(False)
        layout.addWidget(self.watershedCheck)
        # The country's regional analysis (terrain/sources/: its OPTION), one
        # check under the others when the preview is in that country. Its
        # row is kept while it is hidden, as the empty row under it.
        self.regionalCheck = QCheckBox(box)
        # On by default; it takes effect only while shown and not greyed
        # (a DEM source chosen), see _terrain_specification.
        self.regionalCheck.setChecked(True)
        policy = self.regionalCheck.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.regionalCheck.setSizePolicy(policy)
        self.regionalCheck.hide()
        self._regionalOption = None
        # Empty rows under the checks keep room for the DEM and the base map
        # on the right.
        # (Their height follows the check box: _apply_font_sizes.)
        self._watershedSpacerRows = []
        for _row in range(1):
            spacer_row = QWidget(box)
            layout.addWidget(spacer_row)
            self._watershedSpacerRows.append(spacer_row)
        layout.addStretch(1)
        # The regional analysis apart from the basic ones, at the bottom.
        layout.addWidget(self.regionalCheck)
        # Checks are in run order; the layers come out in drawing order.
        self.layerOrderArrows = LayerOrderArrows(
            [
                ("hillshade", self.hillshadeCheck),
                ("slope", self.slopeCheck),
                ("cs_map", self.csMapCheck),
                ("contours", self.contoursCheck),
                ("watershed", self.watershedCheck),
            ],
            [
                ("watershed", tr("Catchments", "流域範囲")),
                ("contours", tr("Contours", "等高線")),
                ("slope", tr("Slope", "傾斜")),
                ("hillshade", tr("Hillshade", "陰影起伏")),
                ("cs_map", tr("CS Map", "CS立体図")),
                ("dem", tr("DEM", "DEM")),
                # Not made by the analysis: drawn under its layers.
                ("base_map", tr("Base map", "ベースマップ")),
            ],
            box,
        )
        self.layerOrderArrows.setToolTip(
            tr(
                "Layers come out in this order (top is drawn on top), "
                "whatever the order of the checks.",
                "できるレイヤーはこの順に並びます（上ほど上に描かれます）。"
                "チェックの並びとは順番が変わります。",
            )
        )
        outer.addWidget(self.layerOrderArrows, 1)
        self._restore_analysis_checks()
        return box

    def _analysis_check_settings(self):
        ('The analysis checks remembered between openings: (settings key, '
         'check, default).')
        return (
            ("hillshade", self.hillshadeCheck, True),
            ("slope", self.slopeCheck, True),
            ("cs_map", self.csMapCheck, True),
            ("contours", self.contoursCheck, True),
            ("watershed", self.watershedCheck, False),
            ("regional", self.regionalCheck, True),
        )

    def _restore_analysis_checks(self):
        """Tick the analysis checks as they were last chosen (QGIS settings:
        kept over reloads and restarts), and remember each click. Only a
        click is remembered: opening a saved analysis sets the checks to
        its outputs without changing the choice."""
        settings = QgsSettings()
        for key, check, default in self._analysis_check_settings():
            setting = ANALYSIS_CHECK_KEY + key
            # Not blocked: the layer order arrows follow the checks.
            check.setChecked(settings.value(setting, default, type=bool))
            check.clicked.connect(
                lambda on, setting=setting: QgsSettings().setValue(
                    setting, bool(on)
                )
            )

    def _update_regional_option(self, *args):
        """Offer the regional analysis for the chosen DEM's country, or the
        country at the preview centre when the source has no country."""
        del args
        option = None
        centre = self._preview_center84()
        if centre is not None and not self._in_management():
            # The preview centre can be offshore while a regional DEM still
            # covers land in the view. The chosen source identifies the
            # country of that analysis in this case.
            code = (
                dem_sources.country_for(self._effective_source_key())
                if self._dem_source_available()
                else None
            )
            if code is None:
                # A country's own outline is finer at its borders than
                # QGIS's world map.
                code = country_by_outline(*centre)
                if code is None:
                    found = world_country.country_at(*centre)
                    code = found[0] if found else None
            option = sources.regional_option(code) if code else None
        if option is self._regionalOption:
            self._update_regional_enabled()
            return
        self._regionalOption = option
        check = self.regionalCheck
        if option is None:
            # The tick is kept for when the preview comes back; while hidden
            # the check is not used.
            check.hide()
            return
        check.setText(tr("Regional", "地域"))
        check.show()
        self._update_regional_enabled()

    def _update_regional_enabled(self, *args):
        ('The regional check is greyed until a DEM source is chosen (2. '
         'DEM), and for a source its OPTION does not list ("sources").')
        del args
        if hasattr(self, "regionalCheck"):
            option = self._regionalOption
            wanted = (option or {}).get("sources")
            self.regionalCheck.setEnabled(
                bool(self._dem_source_key())
                and self._dem_source_available()
                and (not wanted or self._effective_source_key() in wanted)
            )
            if option is not None:
                lines = [tr(*option.get("tooltip", option["label"]))]
                note = self._regional_first_note()
                if note:
                    lines.append(note)
                self.regionalCheck.setToolTip("\n".join(lines))

    def _regional_first_note(self):
        """What the country's regional analysis fetches the first time only
        (its route's first_fetch_note), or ""."""
        option = self._regionalOption
        if option is None:
            return ""
        _option, route = sources.option_by_key(option["key"])
        note = (
            getattr(route, "first_fetch_note", None)
            if route is not None
            else None
        )
        try:
            text = note(dem_store.chosen_folder() or "") if note else None
        except Exception:  # noqa: BLE001 - only a note
            text = None
        return tr(*text) if text else ""

    def _update_watershed_option(self, *args):
        """The catchment map is offered only with the preview extent."""

        del args
        extent_mode = self.mapExtentAreaRadio.isChecked()
        self.watershedCheck.setEnabled(extent_mode)
        if not extent_mode:
            tip = tr(
                "Available with “Use preview map extent”.",
                "「画面の範囲を使用」のときに使えます。",
            )
        elif watershed.catchment_engine() == "grass":
            tip = tr(
                "Catchments by valley (GRASS r.watershed, MFD). "
                "The DEM is fetched wider than the preview.",
                "谷ごとの流域を求めます（GRASS r.watershed・MFD）。"
                "プレビューより広くDEMを取得します。",
            )
        else:
            tip = tr(
                "Catchments by valley (computed in the plugin, MFD; close to "
                'GRASS r.watershed). The DEM is fetched wider than the '
                'preview.',
                "谷ごとの流域を求めます（プラグイン内の計算・MFD。GRASS r.watershedに近い結果）。"
                "プレビューより広くDEMを取得します。",
            )
        self.watershedCheck.setToolTip(tip)

    def _watershed_toggled(self, checked):
        if checked:
            self.resultEdit.setPlainText(_watershed_status_text())
        elif self.resultEdit.toPlainText() in _WATERSHED_STATUS_TEXTS:
            self.resultEdit.clear()

    def _build_analysis_name_box(self):
        box = QGroupBox(tr("Analysis name", "解析名"))
        layout = QVBoxLayout(box)
        self.analysisNameEdit = QLineEdit(box)
        self.analysisNameEdit.setPlaceholderText(tr("Analysis name", "解析名"))
        layout.addWidget(self.analysisNameEdit)
        self.analysisNameEdit.textChanged.connect(self._analysis_name_changed)
        # Normally the timestamp note; a red warning while the name is taken.
        self.analysisNameNote = QLabel(_timestamp_note_text(), box)
        self.analysisNameNote.setWordWrap(True)
        self.analysisNameNote.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self.analysisNameNote)
        return box

    def _analysis_name_taken(self):
        name = self.analysisNameEdit.text().strip()
        directory = QgsProject.instance().absolutePath()
        if not name or not directory:
            return False
        return os.path.exists(packages.package_path(directory, name))

    def _analysis_name_changed(self, *args):
        del args
        self._update_run_button()

    def _update_run_button(self):
        """Run is unavailable while the name belongs to a saved analysis."""

        if not hasattr(self, "runButton") or not hasattr(
            self, "analysisNameNote"
        ):
            return  # still building the window
        if getattr(self, "_terrainWorker", None) is not None:
            return  # the button is the Stop button now
        taken = self._analysis_name_taken()
        self.runButton.setEnabled(not taken)
        tip = _name_taken_text() if taken else ""
        self.analysisNameEdit.setToolTip(tip)
        note = self.analysisNameNote
        note.setText(
            _name_taken_short_text() if taken else _timestamp_note_text()
        )
        note.setStyleSheet(
            "color: #c0392b; font-weight: bold; " + PLUGIN_SIZE_RULE
            if taken
            else ""
        )

    def _build_saved_analyses_box(self, parent):
        box = QGroupBox(
            tr("Load analysis results", "解析結果の読み込み"), parent
        )
        form = QFormLayout(box)

        saved_row = QWidget(box)
        saved_layout = QHBoxLayout(saved_row)
        saved_layout.setContentsMargins(0, 0, 0, 0)
        saved_layout.setSpacing(4)
        self.savedAnalysisCombo = QComboBox(saved_row)
        self.savedAnalysisCombo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.savedAnalysisCombo.setMinimumContentsLength(12)
        self.loadAnalysisButton = QPushButton(tr("Load", "読込"), saved_row)
        self.openAnalysisFolderButton = QPushButton(
            # Leading/trailing spaces give the longer label breathing room.
            tr("   Open folder   ", "   フォルダを開く   "),
            saved_row,
        )
        self.openAnalysisFolderButton.setToolTip(
            tr(
                "Opens the folder that holds the analysis ZIP files.\n"
                "The ZIP chosen in the list is shown selected.",
                "解析のZIPファイルを置いているフォルダを開きます。\n"
                "一覧で選んでいるZIPは、選択された状態で表示されます。",
            )
        )
        self.openAnalysisFolderButton.clicked.connect(
            self._open_analysis_folder
        )
        saved_layout.addWidget(self.savedAnalysisCombo, 1)
        saved_layout.addWidget(self.loadAnalysisButton)
        saved_layout.addWidget(self.openAnalysisFolderButton)

        self.refreshAnalysesButton = QToolButton(saved_row)
        self.refreshAnalysesButton.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload)
        )
        self.refreshAnalysesButton.setAutoRaise(True)
        self.refreshAnalysesButton.setToolTip(
            tr(
                "Rebuild the list from the analysis folder.",
                "解析フォルダから一覧を作り直します。",
            )
        )
        self.refreshAnalysesButton.clicked.connect(
            lambda: self._refresh_saved_analyses()
        )
        saved_layout.addWidget(self.refreshAnalysesButton)
        form.addRow(tr("Results", "解析結果"), saved_row)
        return box

    def _build_result_box(self):
        box = QGroupBox(tr("Status", "状態"))
        layout = QVBoxLayout(box)
        # A browser for the links some messages hold (the coverage update);
        # they are handled here, not opened.
        self.resultEdit = QTextBrowser(box)
        self.resultEdit.setReadOnly(True)
        self.resultEdit.setOpenLinks(False)
        self.resultEdit.setOpenExternalLinks(False)
        self.resultEdit.anchorClicked.connect(self._status_link_clicked)
        layout.addWidget(self.resultEdit)
        # Shown at the right of the heading while an analysis runs.
        self.memoryMeter = _add_memory_meter(box)
        return box

    def _build_buttons(self):
        row = QHBoxLayout()
        self.languageButton = QPushButton(
            tr("Language: English", "言語：日本語")
        )
        self.languageButton.setToolTip(
            tr("Switch to Japanese.", "英語へ切り替えます。")
        )
        # The manual (HTML) in the browser, at the right of the language.
        self.manualButton = QPushButton(tr("Manual", "マニュアル"))
        self.manualButton.setToolTip(
            tr(
                "Open the manual in the browser.",
                "マニュアルをブラウザで開きます。",
            )
        )
        self.manualButton.clicked.connect(self._open_manual)
        self.closeButton = QPushButton(tr("Close", "閉じる"))
        self.maps4qgisLink = QLabel('<a href="maps4qgis">Maps4QGIS</a>')
        self.maps4qgisLink.setTextFormat(Qt.TextFormat.RichText)
        self.maps4qgisLink.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        # Handle the local desktop link in the dialog.
        self.maps4qgisLink.setOpenExternalLinks(False)
        self.maps4qgisLink.linkActivated.connect(self._open_maps_link)
        self.maps4qgisLink.setToolTip(
            tr(
                ('Open the Maps4QGIS desktop map. It can import GeoPDF '
                 'and show terrain in 3D with a DEM.'),
                "Maps4QGIS のデスクトップ地図を開きます。GeoPDFを読み込み、DEMで地形を3D表示できます。",
            )
        )

        row.addWidget(self.languageButton)
        row.addWidget(self.manualButton)
        row.addStretch(1)
        row.addWidget(self.maps4qgisLink)
        row.addSpacing(12)
        row.addWidget(self.closeButton)
        return row

    def _open_manual(self):
        """Open the manual (HTML beside the plugin) in the browser. Its
        language follows the browser and can be switched in the manual (as
        in G.S.I. and Fundamental GeoPackage Builder: a URL with
        #lang=... did not open in the Flatpak QGIS)."""
        path = os.path.join(os.path.dirname(__file__), MANUAL_FILE)
        if not os.path.exists(path):
            QMessageBox.warning(
                self,
                self.windowTitle(),
                tr(
                    "The manual could not be found.",
                    "マニュアルが見つかりませんでした。",
                ),
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _apply_font_sizes(self):
        """Sizes measured from the text, once the window is built.

        The text has the plugin's fixed size (ui_fonts); measured here: the
        buttons beside combos, the DEM note's two lines and the room kept
        under the analysis checks.
        """

        # The DEM note: always three lines high so the section keeps its
        # height whichever source is chosen. The label measures the lines
        # itself: line spacing alone can be less than a line's height (some
        # fonts), and a wrapping label adds a little room, so a height from
        # the line spacing cut off the last line.
        note = self.demSourceNote
        note.setContentsMargins(0, 0, 0, 0)
        text = note.text()
        note.setText("M\nM\nM")
        note.setFixedHeight(note.heightForWidth(1000))
        note.setText(text)

        for row in self._watershedSpacerRows:
            row.setFixedHeight(self.watershedCheck.sizeHint().height())

        # Buttons as high as the combos beside them.
        combo_height = self.savedAnalysisCombo.sizeHint().height()
        self.loadAnalysisButton.setFixedHeight(combo_height)
        self.openAnalysisFolderButton.setFixedHeight(combo_height)
        self.refreshAnalysesButton.setFixedSize(combo_height, combo_height)
        self.imageFormatButton.setFixedHeight(
            self.exportImageButton.sizeHint().height()
        )
        self.layoutPaperButton.setFixedHeight(
            self.exportLayoutButton.sizeHint().height()
        )
        for button, _in_use in self._visibility_buttons():
            button.setFixedHeight(button._combo.sizeHint().height())

        # The paper scale box follows its text, as the scale text does in
        # analysis management (_update_preview_status): the room for its
        # button and margins is measured here, once the font is known.
        scale_box = self.previewScaleCombo
        option = QStyleOptionComboBox()
        scale_box.initStyleOption(option)
        self._scaleBoxExtra = scale_box.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxArrow,
            scale_box,
        ).width() + 12
        self._update_preview_status()

        # The preview's status row: square buttons as high as the paper
        # combo; the tool panel's buttons fit inside its frame.
        side = self.paperSizeCombo.sizeHint().height()
        for button in (self.mainViewButton, self.toMainViewButton):
            button.setFixedSize(side, side)
        orientation = self.previewOrientationButton
        orientation.setFixedSize(
            max(
                side + 4,
                orientation.fontMetrics().horizontalAdvance("A↕") + 12,
            ),
            side,
        )
        inner = max(16, side - 4)
        for button in (
            self.mapNavigationButton,
            self.polygonSelectButton,
            self.clearSelectionButton,
        ):
            button.setFixedSize(inner, inner)
        self.previewToolPanel.adjustSize()

        # Labels of the layer-choice rows: one width, the longest.
        align_layer_choice_labels(
            self.managementPanel.optionalLabels() + self._previewLayerLabels
        )

    def _open_maps_link(self, *args):
        if self._in_management():
            self._open_maps4qgis()
        else:
            try:
                QDesktopServices.openUrl(QUrl(get_server().desktop_url()))
            except OSError as error:
                self._show_status(str(error))

    def _open_maps4qgis(self):
        ("Make the current preview's GeoPDF, then open the guided local "
         'app.')

        if (
            self._geoPdfTask is not None
            or self._maps4qgisPackageTask is not None
        ):
            return
        package_path = self._managementPackagePath
        if not package_path:
            return
        try:
            manifest = packages.read_manifest(package_path)
        except packages.PackageError as error:
            self._show_status(str(error))
            return
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setWindowTitle("Maps4QGIS")
        box.setIcon(QMessageBox.Icon.Information)
        # Rich text, for room between the lines (_spaced_lines).
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            _spaced_lines(tr(
                "Make a GeoPDF with the preview's settings (layers, paper "
                "and resolution) and open Maps4QGIS in the browser.\n"
                "The GeoPDF is saved in the ZIP, as the analysis is.",
                "プレビューの設定（レイヤー・用紙設定・解像度）でGeoPDFを作成し"
                "ブラウザでMaps4QGISを開きます。\n"
                "作成したGeoPDFは解析と同様にZIPで保存されます。",
            ))
        )
        if (manifest.get("outputs") or {}).get("dem_geopdf"):
            box.setInformativeText(
                _spaced_lines(tr(
                    "The GeoPDF in the ZIP can be used as a map with its "
                    "position. The dem_for_geopdf.tif saved with it is meant "
                    "as the DEM in Maps4QGIS and Avid Maps Extra. Share the "
                    "ZIP, or unpack it into a folder, to use them.",
                    "ZIP内のGeoPDFは位置情報付きマップとして利用できます。"
                    "また同様に保存されているdem_for_geopdf.tifはdemとして"
                    "Maps4QGIS、Avid Maps Extraでの利用を想定しています。"
                    "ZIPは共有やディレクトリに展開して利用してください。",
                ))
            )
        else:
            box.setInformativeText(
                _spaced_lines(tr(
                    "Analyses made with earlier versions have no "
                    "dem_for_geopdf.tif. Import in 2D, or try choosing a "
                    "suitable DEM or fetching one automatically.",
                    "旧バージョンで作成された解析はdem_for_geopdf.tifがありません。"
                    "2Dで取り込むか、または適切なDEMの選択・自動取得を試してください。",
                ))
            )
        start = box.addButton(
            tr("Open Maps4QGIS", "Maps4QGISを開く"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        normal = box.addButton(
            tr("Open without guide", "案内なしで開く"),
            QMessageBox.ButtonRole.ActionRole,
        )
        mobile = box.addButton(
            tr("Mobile PWA", "スマホ用PWA"), QMessageBox.ButtonRole.ActionRole
        )
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(start)
        box.exec()
        if box.clickedButton() is mobile:
            QDesktopServices.openUrl(QUrl(AVID_MAPS_URL))
            return
        if box.clickedButton() is normal:
            try:
                url = get_server().desktop_url()
            except OSError as error:
                self._show_status(str(error))
                return
            QDesktopServices.openUrl(QUrl(url))
            return
        if box.clickedButton() is not start:
            return
        if not self._confirm_wms_export() or not self._confirm_field_crs():
            return
        dpi = self._checked_export_dpi(
            self.geoPdfDpiCombo,
            tr("Large GeoPDF", "大きなGeoPDF"),
            tr(
                "{} at {} dpi makes images of {:,} × {:,} pixels.",
                "{}・{} dpiでは画像部分が{:,} × {:,}画素になります。",
            ),
        )
        if dpi is None:
            return
        self._start_packaged_geopdf(package_path, dpi, open_maps=True)

    def _start_packaged_geopdf(
        self, package_path, dpi, open_maps=False, copy_to=None
    ):
        """Make the preview's GeoPDF, put it in the analysis ZIP (with the
        DEM fitted to it) and in the exports folder, then open Maps4QGIS
        (``open_maps``) or copy it to ``copy_to`` (the GeoPDF button)."""

        width_mm, height_mm = self._paper_size_mm()
        folder = packages.export_directory(package_path)
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as error:
            self._show_status(str(error))
            return False
        temporary = os.path.join(
            folder, ".geopdf.{}.pdf".format(uuid.uuid4().hex)
        )
        extent = self.previewCanvas.extent()
        self._maps4qgisPending = {
            "package": package_path,
            "temporary": temporary,
            "destination": os.path.join(folder, "geopdf.pdf"),
            "open_maps": open_maps,
            "copy_to": copy_to,
            # The legend PDFs of the layers drawn in it (the members, once
            # each).
            "legends": list(dict.fromkeys(
                layer.customProperty(LEGEND_PDF_PROPERTY)
                for layer in self._previewSourceLayers
                if layer is not None
                and layer.customProperty(LEGEND_PDF_PROPERTY)
            )),
            "crs_wkt": gdal_wkt(
                self.previewCanvas.mapSettings().destinationCrs()
            ),
            "bounds": (
                extent.xMinimum(),
                extent.yMinimum(),
                extent.xMaximum(),
                extent.yMaximum(),
            ),
        }
        self._start_geopdf_task(
            temporary,
            dpi,
            int(round(width_mm / 25.4 * dpi)),
            int(round(height_mm / 25.4 * dpi)),
            finished=self._maps4qgis_pdf_finished,
        )
        return True

    def _copy_packaged_geopdf(self, pending, source, zip_error=None):
        """The GeoPDF button's copy at the chosen place; its status. The
        copy is made even when the ZIP could not take the GeoPDF."""

        try:
            # The exports folder's geopdf.pdf may itself be the place chosen.
            if not (
                os.path.exists(pending["copy_to"])
                and os.path.samefile(source, pending["copy_to"])
            ):
                shutil.copyfile(source, pending["copy_to"])
        except OSError as error:
            self._show_status(
                tr(
                    "The GeoPDF could not be saved: {}",
                    "GeoPDFを保存できませんでした：{}",
                ).format(error)
            )
            return
        text = tr("GeoPDF saved: {}", "GeoPDFを保存しました：{}").format(
            pending["copy_to"]
        )
        if zip_error is None:
            text += "\n" + tr(
                "It was also put in the analysis ZIP, with the DEM for it.",
                "解析ZIPにも、合わせたDEMとともに入れました。",
            )
        else:
            text += "\n" + tr(
                "It could not be put in the analysis ZIP: {}",
                "解析ZIPには入れられませんでした：{}",
            ).format(zip_error)
        text += self._write_geopdf_legends(
            pending, [pending["copy_to"], pending["destination"]]
        )
        self._show_status(text)

    def _write_geopdf_legends(self, pending, pdf_paths):
        """The legend PDFs of the layers drawn in the GeoPDF, from the
        analysis ZIP, beside each GeoPDF (<GeoPDF name>_<legend name>);
        the status lines."""
        import zipfile

        written, errors = [], []
        targets = list(dict.fromkeys(
            os.path.abspath(path) for path in pdf_paths if path
        ))
        for member in pending.get("legends") or []:
            try:
                with zipfile.ZipFile(pending["package"]) as archive:
                    data = archive.read(member)
            except (OSError, KeyError, zipfile.BadZipFile) as error:
                errors.append(str(error))
                continue
            for pdf in targets:
                if not os.path.isdir(os.path.dirname(pdf)):
                    continue
                path = "{}_{}".format(
                    os.path.splitext(pdf)[0], os.path.basename(member)
                )
                try:
                    with open(path, "wb") as handle:
                        handle.write(data)
                    written.append(path)
                except OSError as error:
                    errors.append(str(error))
        text = ""
        if written:
            text += "\n" + tr(
                ("The legend PDFs of the data chosen on the preview were "
                 "written beside the GeoPDF."),
                "プレビューで選んだデータの凡例PDFを、GeoPDFと同じフォルダに出力しました。",
            )
        if errors:
            text += "\n" + tr(
                "A legend PDF could not be written: {}",
                "凡例PDFを出力できませんでした：{}",
            ).format(errors[0])
        return text

    def _maps4qgis_pdf_finished(self, task, ok):
        pending = self._maps4qgisPending
        if not pending:
            return
        if not ok:
            self._maps4qgisPending = None
            self.languageButton.setEnabled(True)
            self.maps4qgisLink.setEnabled(True)
            if os.path.exists(pending["temporary"]):
                os.remove(pending["temporary"])
            return
        self._show_status(
            tr(
                "Adding the GeoPDF to the analysis ZIP...",
                "GeoPDFを解析ZIPへ追加しています…",
            )
        )
        package_task = _PackageGeoPdfTask(
            pending["package"],
            pending["temporary"],
            pending["crs_wkt"],
            pending["bounds"],
        )
        package_task.taskCompleted.connect(
            lambda: self._maps4qgis_package_finished(package_task, True)
        )
        package_task.taskTerminated.connect(
            lambda: self._maps4qgis_package_finished(package_task, False)
        )
        self._maps4qgisPackageTask = package_task
        self.exportGeoPdfButton.setEnabled(False)
        QgsApplication.taskManager().addTask(package_task)

    def _maps4qgis_package_finished(self, task, ok):
        self._maps4qgisPackageTask = None
        pending = self._maps4qgisPending
        self._maps4qgisPending = None
        if sip.isdeleted(self) or not pending:
            _remove_temporary_file(task.stagedPackage)
            _remove_temporary_file(task.stagedFolderDem)
            if pending:
                _remove_temporary_file(pending["temporary"])
            return
        self.exportGeoPdfButton.setEnabled(True)
        self.languageButton.setEnabled(True)
        self.maps4qgisLink.setEnabled(True)
        if not ok:
            if pending.get("copy_to"):
                self._copy_packaged_geopdf(
                    pending, pending["temporary"], task.errorMessage
                )
            else:
                self._show_status(
                    tr(
                        "Could not add GeoPDF to the analysis ZIP: {}",
                        "GeoPDFを解析ZIPへ追加できませんでした：{}",
                    ).format(task.errorMessage)
                )
            _remove_temporary_file(pending["temporary"])
            return
        package_path = pending["package"]
        project = QgsProject.instance()
        was_managing = self._managementPackagePath == package_path
        had_layers = bool(_package_layers(package_path))
        checked_members = {
            _layer_member(project.mapLayer(layer_id), package_path)
            for layer_id in (
                self.managementPanel.checkedLayerIds() if was_managing else []
            )
            if project.mapLayer(layer_id) is not None
        }
        base_map = self._package_base_map(package_path)
        # The QGIS /vsizip/ providers keep the ZIP open on Windows. Follow
        # the same release-and-restore sequence used by analysis renaming.
        if was_managing:
            self._exit_management()
        self.previewCanvas.stopRendering()
        self.mainCanvas.stopRendering()
        self._remove_package_layers(package_path)
        _prune_empty_output_groups(project.layerTreeRoot())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        package_error = None
        try:
            _retry_while_locked(
                lambda: os.replace(task.stagedPackage, package_path)
            )
        except OSError as error:
            package_error = error
        finally:
            _remove_temporary_file(task.stagedPackage)
            try:
                manifest = packages.read_manifest(package_path)
            except packages.PackageError:
                manifest = None
            if manifest is not None and had_layers:
                self._add_package_layers(package_path, manifest)
                checked_ids = [
                    layer.id()
                    for layer in _package_layers(package_path)
                    if _layer_member(layer, package_path) in checked_members
                ]
                if was_managing:
                    self._enter_management(package_path, checked_ids)
                self._restore_package_base_map(package_path, base_map)
            self._refresh_saved_analyses(package_path)
        if package_error is not None:
            if pending.get("copy_to"):
                self._copy_packaged_geopdf(
                    pending, pending["temporary"], package_error
                )
            else:
                self._show_status(
                    tr(
                        "Could not add GeoPDF to the analysis ZIP: {}",
                        "GeoPDFを解析ZIPへ追加できませんでした：{}",
                    ).format(package_error)
                )
            _remove_temporary_file(pending["temporary"])
            _remove_temporary_file(task.stagedFolderDem)
            return
        if task.stagedFolderDem:
            try:
                os.replace(task.stagedFolderDem, task.folderDemDestination)
            except OSError as error:
                task.folderDemWarning = str(error)
            finally:
                _remove_temporary_file(task.stagedFolderDem)
        if not pending.get("open_maps"):
            # The GeoPDF button: the exports folder's copy, then the place
            # chosen.
            try:
                os.replace(pending["temporary"], pending["destination"])
                source = pending["destination"]
            except OSError:
                source = pending["temporary"]
            self._copy_packaged_geopdf(pending, source)
            _remove_temporary_file(pending["temporary"])
            return
        try:
            os.replace(pending["temporary"], pending["destination"])
            url = get_server().guided_url(pending["package"])
        except (OSError, packages.PackageError) as error:
            _remove_temporary_file(pending["temporary"])
            self._show_status(
                tr(
                    "GeoPDF was added, but Maps4QGIS could not be opened: {}",
                    "GeoPDFは追加されましたが、Maps4QGISを開けませんでした：{}",
                ).format(error)
            )
            return
        legends = self._write_geopdf_legends(pending, [pending["destination"]])
        if QDesktopServices.openUrl(QUrl(url)):
            self._show_status(
                tr(
                    ('Maps4QGIS opened. GeoPDF: {}\nFollow the steps in '
                     'the browser.'),
                    "Maps4QGISを開きました。GeoPDF：{}\nブラウザの案内に従って進めてください。",
                ).format(pending["destination"])
                + (
                    "\n"
                    + tr(
                        ('The DEM already in the exports folder could not '
                         'be updated: {}'),
                        "exportsフォルダにあるDEMを更新できませんでした：{}",
                    ).format(task.folderDemWarning)
                    if task.folderDemWarning
                    else ""
                )
                + legends
            )
        else:
            self._show_status(
                tr(
                    ('GeoPDF was saved, but the browser could not be '
                     'opened: {}'),
                    "GeoPDFは保存しましたが、ブラウザを開けませんでした：{}",
                ).format(url)
            )

    def _package_base_map(self, package_path):
        """The analysis layer chosen as the base map (the analysis
        orthophoto, ...), for choosing it again after the analysis's layers
        are loaded again (new layer IDs): (ZIP member, layer name, layer
        ID), or None. The name too: a regional layer can read a basic
        file."""

        layer = self.baseMapCombo.currentLayer()
        if layer is None or layer.customProperty(
            "qlae/package_path", ""
        ) != os.path.abspath(package_path):
            return None
        return (_layer_member(layer, package_path), layer.name(), layer.id())

    def _restore_package_base_map(self, package_path, base_map):
        """Choose again, as the base map, the analysis layer that was it
        (see _package_base_map)."""

        if base_map is None:
            return
        member, name, old_id = base_map
        layer = next(
            (
                layer
                for layer in _package_layers(package_path)
                if _layer_member(layer, package_path) == member
                and layer.name() == name
            ),
            None,
        )
        if layer is None:
            return
        # The lists do not have the layers loaded again yet.
        self._refresh_preview_layer_choices()
        self.baseMapCombo.setLayer(layer)
        if self.baseMapCombo.currentLayer() is not layer:
            return
        # A choice kept in the project follows to the new layer ID.
        if _stored_preview_layer_id(_PREVIEW_BASE_MAP_KEY) == old_id:
            self._store_layer_choice(_PREVIEW_BASE_MAP_KEY, self.baseMapCombo)
        self._update_preview_layers()

    def _refresh_preview_layer_choices(self, *args):
        del args
        if not self._alive():
            return
        if self._in_management():
            # After the current add/remove batch (e.g. a package reload).
            QTimer.singleShot(0, self._refresh_management_layers)
        current_aoi = self.aoiLayerCombo.currentLayer()
        current_optionals = [
            combo.currentLayer()
            for _key, combo in self._optional_layer_combos()
        ]
        current_overlay = self.overlayLayerCombo.currentLayer()
        current_base = self.baseMapCombo.currentLayer()
        tree_layers = QgsProject.instance().layerTreeRoot().layerOrder()
        polygon_layers = [
            layer
            for layer in tree_layers
            if layer.type() == Qgis.LayerType.Vector
            and layer.geometryType() == Qgis.GeometryType.Polygon
        ]
        base_layers = [
            layer for layer in tree_layers if _is_base_preview_layer(layer)
        ]
        overlay_layers = [
            layer for layer in tree_layers if not _is_base_preview_layer(layer)
        ]
        # Optional layers: any project layer except this plugin's own results
        # (those are chosen in the analysis list).
        optional_layers = [
            layer
            for layer in tree_layers
            if not layer.customProperty("qlae/package_path", "")
        ]
        self.aoiLayerCombo.setLayers(polygon_layers)
        self.overlayLayerCombo.setLayers(overlay_layers)
        self.baseMapCombo.setLayers(base_layers)
        for (key, combo), current in zip(
            self._optional_layer_combos(), current_optionals
        ):
            combo.setLayers(optional_layers)
            if current is not None and current in optional_layers:
                combo.setLayer(current)
            else:
                stored, layer = _stored_preview_layer(key, optional_layers)
                if stored:
                    combo.setLayer(layer)

        stored_aoi_ok, stored_aoi = _stored_preview_layer(
            _AREA_POLYGON_KEY, polygon_layers
        )
        if current_aoi is not None and current_aoi in polygon_layers:
            self.aoiLayerCombo.setLayer(current_aoi)
        elif stored_aoi_ok and stored_aoi is not None:
            # The polygon layer chosen earlier in this project.
            self.aoiLayerCombo.setLayer(stored_aoi)
        elif not self._aoiChoicesInitialized and polygon_layers:
            active_layer = self.iface.activeLayer()
            if active_layer in polygon_layers:
                self.aoiLayerCombo.setLayer(active_layer)
            else:
                self.aoiLayerCombo.setLayer(polygon_layers[0])
        self._aoiChoicesInitialized = True
        if current_overlay is not None and current_overlay in overlay_layers:
            self.overlayLayerCombo.setLayer(current_overlay)
        else:
            stored, overlay = _stored_preview_layer(
                _PREVIEW_OVERLAY_KEY, overlay_layers
            )
            if stored:
                self.overlayLayerCombo.setLayer(overlay)
        stored_base, stored_base_layer = _stored_preview_layer(
            _PREVIEW_BASE_MAP_KEY, base_layers
        )
        if current_base is not None and current_base in base_layers:
            self.baseMapCombo.setLayer(current_base)
        elif stored_base:
            # A stored empty choice means "no base map" and is kept as is.
            self.baseMapCombo.setLayer(stored_base_layer)
        elif self.baseMapCombo.currentLayer() is None:
            # Prefer the lowest visible network layer, which is commonly the
            # base map in the QGIS layer stack.
            for layer in reversed(self.mainCanvas.layers()):
                if layer in base_layers:
                    self.baseMapCombo.setLayer(layer)
                    break
        self._restore_visibility_choices()
        self._update_preview_layers()

    def _stored_layer_combos(self):
        """Layer combos whose user choice is kept in the project."""

        return (
            (_AREA_POLYGON_KEY, self.aoiLayerCombo),
            (_PREVIEW_OVERLAY_KEY, self.overlayLayerCombo),
            (_PREVIEW_BASE_MAP_KEY, self.baseMapCombo),
        ) + self._optional_layer_combos()

    def _optional_layer_combos(self):
        return (
            (_OPTIONAL_LAYER_1_KEY, self.managementPanel.optionalLayerCombo1),
            (_OPTIONAL_LAYER_2_KEY, self.managementPanel.optionalLayerCombo2),
        )

    def _visibility_choices(self):
        """(on/off button, its layer combo, project key of its on/off)."""

        optional_1, optional_2 = (
            self.managementPanel.optionalVisibilityButtons()
        )
        return (
            (
                self.overlayVisibilityButton,
                self.overlayLayerCombo,
                _OVERLAY_ON_KEY,
            ),
            (self.baseVisibilityButton, self.baseMapCombo, _BASE_MAP_ON_KEY),
            (
                optional_1,
                self.managementPanel.optionalLayerCombo1,
                _OPTIONAL_LAYER_1_ON_KEY,
            ),
            (
                optional_2,
                self.managementPanel.optionalLayerCombo2,
                _OPTIONAL_LAYER_2_ON_KEY,
            ),
        )

    def _stored_on(self, key, combo):
        """On/off for the combo's layer: the stored click, else on."""

        if combo.currentLayer() is None:
            return None
        value, ok = QgsProject.instance().readBoolEntry(
            _PROJECT_SCOPE, key, True
        )
        return bool(value) if ok else True

    def _store_on(self, key, on):
        project = QgsProject.instance()
        value, ok = project.readBoolEntry(_PROJECT_SCOPE, key, True)
        if not ok or bool(value) != bool(on):
            project.writeEntry(_PROJECT_SCOPE, key, bool(on))

    def _layer_chosen(self, button, combo, key):
        """The user chose a layer: it is on (an earlier click is dropped)."""

        project = QgsProject.instance()
        _value, ok = project.readBoolEntry(_PROJECT_SCOPE, key, True)
        if ok:
            project.removeEntry(_PROJECT_SCOPE, key)
        button.setWanted(True if combo.currentLayer() is not None else None)

    def _restore_visibility_choices(self):
        for button, combo, key in self._visibility_choices():
            button.setWanted(self._stored_on(key, combo))
        # The analysis orthophoto's tick follows the base map's on/off.
        self._mainLayersTimer.start()

    def _store_layer_choice(self, key, combo):
        project = QgsProject.instance()
        layer_id = _layer_id(combo.currentLayer()) or ""
        value, ok = project.readEntry(_PROJECT_SCOPE, key, "")
        if not ok or value != layer_id:
            project.writeEntry(_PROJECT_SCOPE, key, layer_id)

    def _project_was_read(self, *args):
        """Restore the stored choices once the project has finished loading.

        While a project is read, the layer lists are rebuilt before the layer
        tree is complete, so the stored layers may not be in them yet.
        """

        del args

        def restore():
            # Another project: the analysis shown may not be in it.
            if self._in_management() and self._managementPackagePath not in (
                session.session_package_paths()
            ):
                self._exit_management()
            self._refresh_preview_layer_choices()
            self._apply_stored_preview_layer_choices()
            stored_landscape = self._stored_preview_landscape()
            if stored_landscape is not None and not self._in_management():
                self._set_preview_orientation(stored_landscape)
            self._refresh_saved_analyses()
            if self.isVisible():
                self._offer_previous_analysis()

        # After the plugin has removed layers whose ZIP is gone.
        QTimer.singleShot(50, restore)

    def _apply_stored_preview_layer_choices(self, *args):
        """Apply the choices saved in a project that has just been read."""

        del args
        project = QgsProject.instance()
        for key, combo in self._stored_layer_combos():
            layer_id = _stored_preview_layer_id(key)
            if layer_id is None:
                continue
            layer = project.mapLayer(layer_id) if layer_id else None
            if layer_id and layer is None:
                continue
            if layer is None and combo is self.aoiLayerCombo:
                # The area polygon layer has no "empty" choice.
                continue
            combo.setLayer(layer)
        self._restore_visibility_choices()
        self._update_preview_layers()

    # ----- Analysis management mode ---------------------------------------

    def _in_management(self):
        # getattr: events can reach eventFilter while the window is still
        # being built, before this attribute exists.
        return getattr(self, "_managementPackagePath", None) is not None

    def eventFilter(self, watched, event):
        # Events can come in while the window is still being built.
        if getattr(self, "previewCanvas", None) is None:
            return super().eventFilter(watched, event)
        if (
            event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and watched in (self.previewCanvas, self.previewCanvas.viewport())
        ):
            # QgsMapCanvas marks Esc as handled though it does nothing with it
            # (no Esc action in the canvas or these map tools), so the dialog
            # never saw it. Close as Esc does everywhere else in the window.
            self.reject()
            return True
        # Events also come in while the window is still being built, before
        # the preview canvas exists.
        if event.type() == QEvent.Type.Show and watched is getattr(
            self, "previewCanvas", None
        ):
            self._prepare_preview_show()
        if (
            event.type()
            in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove)
            and watched is self.previewCanvas.viewport()
            and not self._in_management()
            and event.buttons()
            & (Qt.MouseButton.LeftButton | Qt.MouseButton.MiddleButton)
            and self.previewCanvas.mapTool() is self.previewPanTool
            and self._at_zoom_out_limit()
        ):
            # At the zoom-out limit the earth is held in place: no dragging.
            return True
        if (
            getattr(self, "_previewAtLimit", False)
            and watched in (self.previewCanvas, self.previewCanvas.viewport())
            and not self._in_management()
            and self._zooms_out(event)
            and self._at_zoom_out_limit()
        ):
            # At the zoom-out limit: zooming further out is not taken, so
            # the preview is not drawn again for nothing.
            return True
        if (
            watched is self.previewCanvas.viewport()
            and not self._in_management()
            and self._centre_snap_event(event)
        ):
            return True
        if (
            self._in_management()
            and event.type() in _PREVIEW_NAVIGATION_EVENTS
            and not (
                event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
                and event.key()
                in (Qt.Key.Key_Escape, Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
            )
        ):
            # The preview is fixed to the analysis; the main map is for looking
            # around. Swallow wheel zoom, drag pan and keyboard navigation
            # (but not Tab, or the focus would stay on the preview).
            return True
        return super().eventFilter(watched, event)

    def _prepare_preview_show(self):
        """Let the preview keep the paper's DPI when it is shown again.

        When the canvas is shown, QGIS sets the screen DPI but keeps the
        magnification (QgsMapCanvas::showEvent in 3.44), so the two no longer
        match and QGIS's lowest magnification (0.1) then stops the DPI from
        going down to the paper's: measured A0 at 96 dpi instead of 15 dpi,
        labels drawn at screen size. This runs before the canvas handles the
        event: back to magnification 1 here, and the paper's magnification
        and the extent are set again after (as after a resize).
        """

        canvas = self.previewCanvas
        if abs(canvas.magnificationFactor() - 1.0) < 1e-9:
            return
        self._queue_preview_extent_restore(QgsRectangle(canvas.extent()))
        canvas.setMagnificationFactor(1.0)

    def _enter_management(self, package_path, checked_ids=None):
        """Switch the right panel and fix the preview to one analysis."""

        package_path = os.path.abspath(package_path)
        layers = _package_layers(package_path)
        if not layers:
            return False
        try:
            manifest = packages.read_manifest(package_path)
        except packages.PackageError:
            return False
        # Show the preview view used when the analysis was run, so the
        # surroundings stay visible. Older packages fall back to the extent
        # of the analysis layers with a small margin.
        extent, landscape = self._saved_preview_view(manifest)
        self._managementMargin = extent is None
        if extent is None:
            extent = self._analysis_preview_extent(layers)
            if extent is None:
                return False
            landscape = extent.width() > extent.height()
        if not self._in_management():
            self._explorePreviewView = self._preview_view_state()
            self._explorePreviewView["preview_landscape"] = (
                self._previewLandscape
            )
        self._managementPackagePath = package_path
        self._managementExtent = extent
        self.resultEdit.clear()
        self.managementPanel.setAnalysis(
            package_path,
            manifest["analysis_name"],
            _analysis_summary(manifest, package_path, include_name=False),
        )
        self.managementPanel.setLayerGroup(
            _package_layer_group(package_path), checked_ids
        )
        self.controlStack.setCurrentWidget(self.managementPanel)
        self._activate_map_navigation()
        self._update_management_controls()
        # Orientation follows the analysis and cannot be changed here.
        self._stablePreviewExtent = QgsRectangle(extent)
        self._set_preview_orientation(landscape)
        self._fit_preview_to_management_extent()
        # The window layout settles after the orientation change; fit again.
        QTimer.singleShot(0, self._fit_preview_to_management_extent)
        return True

    def _finish_management_by_user(self):
        self._exit_management()
        # Nothing is managed any more: take the analysis layers out of the
        # project (the ZIP stays and can be loaded again). Layers written out
        # with the Layers export are ordinary layers and stay.
        self._remove_session_layers()
        self.resultEdit.setPlainText(
            tr(
                'Analysis management finished. The analysis layers were '
                'removed '
                "from the project; the analysis can be loaded again.",
                "解析管理を終了しました。解析のレイヤーはプロジェクトから片付けました"
                "（解析はいつでも読み込めます）。",
            )
        )

    def _exit_management(self, *args):
        del args
        if not self._in_management():
            return
        # The A-series orientation seen in analysis management is kept on
        # leaving it; the view before it is shown again in that orientation
        # (the same centre, all of it in view).
        landscape = self._previewLandscape
        self._managementPackagePath = None
        self._managementExtent = None
        self.resultEdit.clear()
        self.managementPanel.clear()
        # The optional layers are used in analysis management only: their
        # on/off choices are taken out of the layer panel (and kept) when
        # the preview layers are updated below.
        self.controlStack.setCurrentIndex(0)
        self._update_management_controls()
        view = self._explorePreviewView
        self._explorePreviewView = None
        if view:
            self._set_preview_orientation(landscape)
            self._store_preview_orientation()
            self._restore_preview_view(view)
            # Re-apply after the orientation change has resized the window.
            QTimer.singleShot(
                0, lambda state=view: self._restore_preview_and_sync_crs(state)
            )
        else:
            QTimer.singleShot(0, self._sync_preview_crs_from_main)
        self._update_preview_layers()

    def _update_management_controls(self):
        managing = self._in_management()
        self.paperSizeCombo.setToolTip(
            tr(
                "Changing the paper size changes the paper scale; "
                "the saved analysis area and raster resolution stay the same.",
                "Aサイズを変えると紙面縮尺が変わります。保存済みの解析範囲とラスタの解像度は変わりません。",
            )
            if managing
            else tr(
                "Changing the paper size changes the paper scale. "
                "The GeoPDF and image use the selected size.",
                "Aサイズを変えると紙面縮尺が変わります。GeoPDFと画像にも選んだ大きさを使います。",
            )
        )
        if managing:
            self.maps4qgisLink.setText('<a href="maps4qgis">Maps4QGIS</a>')
            self.maps4qgisLink.setToolTip(
                tr(
                    ('Make a GeoPDF of this preview and open the guided '
                     'desktop map.'),
                    "このプレビューのGeoPDFを作り、操作案内付きのデスクトップ地図を開きます。",
                )
            )
        else:
            self.maps4qgisLink.setText('<a href="maps4qgis">Maps4QGIS</a>')
            self.maps4qgisLink.setToolTip(
                tr(
                    "Open the Maps4QGIS desktop map for GeoPDF and 3D DEM.",
                    "GeoPDFとDEMの3D表示に対応したMaps4QGISのデスクトップ地図を開きます。",
                )
            )
        # Navigation tools, main-map sync and orientation are not used while
        # the preview is fixed to an analysis.
        for widget in (
            self.previewToolPanel,
            self.mainViewButton,
            self.previewOrientationButton,
        ):
            widget.setVisible(not managing)
        # The preview is fixed to the analysis: its scale as text only, in
        # the same place (no area, no box to choose from).
        self.previewScaleCombo.setVisible(not managing)
        self.previewManagedScale.setVisible(managing)
        self._update_preview_status()
        if managing:
            self._snapMarker.hide()
        self._update_local_dem_footprint()
        if managing:
            self.previewFrame.setAnalysisGuideVisible(False)
            self.previewRubber.reset(Qgis.GeometryType.Polygon)
        else:
            self._update_analysis_guide()
            self._update_preview_selection_controls()
        # Export stays visible as the goal of the workflow, but it is only
        # usable while an analysis is being managed.
        self.exportBox.setEnabled(managing)
        # The shared status box hints at what this screen is for.
        self.resultEdit.setPlaceholderText(
            tr(
                "Choose what to show in the preview, then export.",
                "プレビューに表示するものを選び、エクスポートします。",
            )
            if managing
            else tr(
                ('Choose an area, DEM source and outputs, then run the '
                 'analysis.'),
                "範囲、DEM取得元、出力を選び、解析を実行します。",
            )
        )

    def _saved_preview_view(self, manifest):
        ('(extent in the preview CRS, landscape) saved at run time, or '
         '(None, None).')

        view = manifest.get("preview_view") or {}
        values = view.get("extent")
        source_crs = QgsCoordinateReferenceSystem.fromWkt(
            view.get("crs_wkt", "")
        )
        if not values or len(values) != 4 or not source_crs.isValid():
            return None, None
        extent = QgsRectangle(*values)
        destination_crs = self.previewCanvas.mapSettings().destinationCrs()
        if destination_crs.isValid() and destination_crs != source_crs:
            try:
                extent = QgsCoordinateTransform(
                    source_crs,
                    destination_crs,
                    QgsProject.instance().transformContext(),
                ).transformBoundingBox(extent)
            except QgsCsException:
                return None, None
        if extent.isEmpty():
            return None, None
        return extent, view.get("orientation") == "landscape"

    def _analysis_preview_extent(self, layers):
        """Combined extent of the analysis layers in the preview CRS."""

        destination_crs = self.previewCanvas.mapSettings().destinationCrs()
        combined = QgsRectangle()
        combined.setNull()
        for layer in layers:
            extent = layer.extent()
            if extent.isEmpty():
                continue
            if (
                destination_crs.isValid()
                and layer.crs().isValid()
                and layer.crs() != destination_crs
            ):
                try:
                    extent = QgsCoordinateTransform(
                        layer.crs(),
                        destination_crs,
                        QgsProject.instance().transformContext(),
                    ).transformBoundingBox(extent)
                except QgsCsException:
                    continue
            combined.combineExtentWith(extent)
        if combined.isNull() or combined.isEmpty():
            return None
        return combined

    def _fit_preview_to_management_extent(self):
        if self._managementExtent is None:
            return
        extent = QgsRectangle(self._managementExtent)
        if self._managementMargin:
            # Layer extent only: a small margin keeps its edge visible.
            extent.scale(1.02)
        self._stablePreviewExtent = QgsRectangle(self._managementExtent)
        self._sync_paper_magnification()
        self._set_preview_extent(extent)
        self.previewCanvas.refresh()
        self._update_preview_status()
        # The tile layers' zoom follows the fitted scale.
        self._previewLayersTimer.start()

    def _refresh_management_layers(self):
        """Rebuild the list after layers were removed or re-added."""

        if not self._in_management():
            return
        path = self._managementPackagePath
        layers = _package_layers(path)
        if not layers:
            self._exit_management()
            return
        # Reloading a package replaces its layers with new IDs; then fall back
        # to the visibility in the QGIS layer panel.
        current_ids = {layer.id() for layer in layers}
        known = current_ids & set(self.managementPanel.layerIds())
        checked_ids = (
            [
                layer_id
                for layer_id in self.managementPanel.checkedLayerIds()
                if layer_id in current_ids
            ]
            if known
            else None
        )
        self.managementPanel.setLayerGroup(
            _package_layer_group(path), checked_ids
        )

    def _rename_analysis(self):
        """Rename the analysis being managed (its ZIP and its stored name)."""

        path = self._managementPackagePath
        if not path:
            return
        if self._imageTask is not None:
            self.resultEdit.setPlainText(
                tr(
                    "Wait until the image is finished.",
                    "画像の作成が終わるまでお待ちください。",
                )
            )
            return
        if (
            self._geoPdfTask is not None
            or self._maps4qgisPackageTask is not None
        ):
            self.resultEdit.setPlainText(
                tr(
                    "Wait until the GeoPDF is finished.",
                    "GeoPDFの作成が終わるまでお待ちください。",
                )
            )
            return
        try:
            old_name = packages.read_manifest(path)["analysis_name"]
        except packages.PackageError:
            self.resultEdit.setPlainText(
                tr(
                    "The analysis results could not be loaded.",
                    "解析結果を読み込めません。",
                )
            )
            return
        text, accepted = ask_text(
            self,
            tr("Rename analysis", "解析名を変更"),
            tr("New analysis name:", "新しい解析名："),
            old_name,
        )
        if not accepted:
            return
        new_name = packages.normalized_name(text)
        if new_name == old_name:
            return
        try:
            new_path = packages.renamed_package_path(path, new_name)
        except packages.PackageError:
            self.resultEdit.setPlainText(
                tr("Enter an analysis name.", "解析名を入力してください。")
            )
            return
        if not packages.is_same_file_path(new_path, path) and os.path.exists(
            new_path
        ):
            self.resultEdit.setPlainText(_name_taken_text())
            return

        # The ZIP is read by the analysis layers and their preview copies:
        # let go of them all before the file is replaced (Windows locks it).
        project = QgsProject.instance()
        checked_members = {
            _layer_member(project.mapLayer(layer_id), path)
            for layer_id in self.managementPanel.checkedLayerIds()
            if project.mapLayer(layer_id) is not None
        }
        base_map = self._package_base_map(path)
        self._exit_management()
        self.previewCanvas.stopRendering()
        self.mainCanvas.stopRendering()
        self._remove_package_layers(path)
        _prune_empty_output_groups(project.layerTreeRoot())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        error = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            new_path = packages.rename_package(
                path, new_name, retry=_retry_while_locked
            )
        except (packages.PackageError, OSError, zipfile.BadZipFile) as caught:
            error = caught
            new_path = path
        finally:
            QApplication.restoreOverrideCursor()

        # Back to the analysis (renamed, or unchanged after a failure).
        self._refresh_saved_analyses(new_path)
        try:
            manifest = packages.read_manifest(new_path)
        except packages.PackageError:
            manifest = None
        entered = False
        if manifest is not None:
            self._add_package_layers(new_path, manifest)
            checked_ids = [
                layer.id()
                for layer in _package_layers(new_path)
                if _layer_member(layer, new_path) in checked_members
            ]
            entered = self._enter_management(new_path, checked_ids)
            self._restore_package_base_map(new_path, base_map)
        if error is not None:
            self.resultEdit.setPlainText(
                tr(
                    "The analysis could not be renamed: {}\n"
                    "The file may be in use. Nothing was changed.",
                    "解析名を変更できませんでした：{}\n"
                    "ファイルが使用中の可能性があります。変更していません。",
                ).format(error)
            )
        elif entered:
            self.resultEdit.setPlainText(
                tr(
                    "Renamed the analysis: {} → {}",
                    "解析名を変更しました：{} → {}",
                ).format(old_name, new_name)
            )

    def _resume_pending_management(self):
        pending = self._pendingManagement
        self._pendingManagement = None
        if pending:
            # A language rebuild is not a screen switch; keep the status.
            text = self.resultEdit.toPlainText()
            self._enter_management(pending["path"], pending.get("checked_ids"))
            self.resultEdit.setPlainText(text)

    # ----------------------------------------------------------------------

    def _write_analysis_visibility(self):
        """Analysis management: the analysis's layers as the preview draws
        them, on or off in the QGIS layer panel, so the main map shows the
        same. A layer is on when it is ticked, or chosen as the base map or
        the overlay with its button on. Turning a layer on turns on its
        groups.
        One way only: the layer panel is not read back; the next change here
        writes all of them again.
        """

        if not self._alive() or not self._in_management():
            return
        root = QgsProject.instance().layerTreeRoot()
        shown = set(self.managementPanel.checkedLayerIds())
        for button, combo in (
            (self.baseVisibilityButton, self.baseMapCombo),
            (self.overlayVisibilityButton, self.overlayLayerCombo),
        ):
            layer = combo.currentLayer()
            if layer is not None and button.wanted():
                shown.add(layer.id())
        decided = []
        LayerVisibilityButton.beginPluginChange()
        try:
            for layer_id in self.managementPanel.layerIds():
                node = root.findLayer(layer_id)
                if node is None:
                    continue
                on = layer_id in shown
                items = [node]
                if on:
                    parent = node.parent()
                    # The root (the only node without a parent) is not a
                    # group to check.
                    while (
                        isinstance(parent, QgsLayerTreeGroup)
                        and parent.parent() is not None
                    ):
                        items.append(parent)
                        parent = parent.parent()
                for item in items:
                    if item.itemVisibilityChecked() != on:
                        item.setItemVisibilityChecked(on)
                decided.extend(items)
        finally:
            LayerVisibilityButton.endPluginChange()
        # The buttons give back what they changed when the QGIS main window
        # comes in front; what is set here stays (it is for the main map).
        for button, _in_use in self._visibility_buttons():
            button.keep(decided)

    def _update_preview_layers(self, *args):
        del args
        if not self._alive():
            return
        overlay = _shown_in_layer_panel(self.overlayLayerCombo.currentLayer())
        base_map = _shown_in_layer_panel(self.baseMapCombo.currentLayer())
        # The polygon layer is also part of the picture: it stays drawn with
        # "Use preview map extent" (only its selection is cleared then).
        aoi_layer = (
            None
            if self._in_management()
            else self.aoiLayerCombo.currentLayer()
        )
        # Canvas order is top to bottom. Analysis management: optional 1,
        # optional 2, the overlay, checked analysis layers (the analysis
        # orthophotos last, see checkedLayerIds), the base map.
        # Otherwise: the AOI, the overlay, the base map. These are the project
        # layers themselves, drawn with their own styles; a layer is listed
        # only once.
        layers = []

        def add(layer):
            if layer is not None and layer not in layers:
                layers.append(layer)

        if self._in_management():
            project = QgsProject.instance()
            for _key, combo in self._optional_layer_combos():
                layer = _shown_in_layer_panel(combo.currentLayer())
                if layer is not overlay and layer is not base_map:
                    add(layer)
            add(overlay)
            for layer_id in self.managementPanel.checkedLayerIds():
                add(project.mapLayer(layer_id))
        else:
            if aoi_layer is not overlay:
                add(aoi_layer)
            add(overlay)
        if base_map is not aoi_layer:
            add(base_map)
        self._previewSourceLayers = list(layers)
        drawn = [self._preview_tile_layer(layer) for layer in layers]
        self.previewCanvas.setLayers(drawn)
        self._drop_unused_tile_copies(drawn)
        self._update_scale_suspension()
        self.previewCanvas.refresh()
        self._refresh_preview_polygon()

    def _preview_tile_layer(self, layer):
        """The layer to draw: in analysis management an XYZ tile layer is
        drawn from a copy fixed to the zoom level of the export."""

        if not self._in_management() or not preview_tiles.is_xyz_layer(layer):
            return layer
        extent = self.previewCanvas.extent()
        crs = self.previewCanvas.mapSettings().destinationCrs()
        paper_width = self._paper_size_mm()[0]
        # The preview shows the paper output, the GeoPDF.
        dpi = self.geoPdfDpiCombo.dpi()
        # The zoom is found by drawing test squares in the background (the
        # tiles may have to be fetched): find it again only when what
        # decides it changed, and meanwhile draw what there is.
        key = (
            layer.source(),
            tuple(
                round(value, 3)
                for value in (
                    extent.xMinimum(),
                    extent.yMinimum(),
                    extent.xMaximum(),
                    extent.yMaximum(),
                )
            ),
            crs.authid() or crs.toWkt(),
            paper_width,
            dpi,
        )
        cached = self._previewTileCopies.get(layer.id())
        known = self._tileZooms.get(layer.id())
        if known is None or known[0] != key:
            self._find_tile_zoom(layer, key, extent, crs, paper_width, dpi)
            return cached[1] if cached is not None else layer
        zoom = known[1]
        if zoom is None:
            return layer
        if cached is not None and cached[0] == zoom:
            return cached[1]
        copy = preview_tiles.fixed_zoom_copy(layer, zoom)
        if copy is None:
            return layer
        if cached is not None:
            cached[1].deleteLater()
        self._previewTileCopies[layer.id()] = (zoom, copy)
        self._watch_tile_source(layer)
        return copy

    def _find_tile_zoom(self, layer, key, extent, crs, paper_width, dpi):
        """Start finding the export's zoom level of a tile layer; the
        preview is drawn again with its copy once it is known."""

        layer_id = layer.id()
        running = self._tileZoomFinders.get(layer_id)
        if running is not None:
            if running[0] == key:
                return
            running[1].cancel()
            running[1].deleteLater()
        finder = preview_tiles.ExportZoomFinder(
            layer, extent, crs, paper_width, dpi, self
        )
        self._tileZoomFinders[layer_id] = (key, finder)

        def found(zoom):
            if (
                sip.isdeleted(self)
                or self._tileZoomFinders.get(layer_id, (None, None))[1]
                is not finder
            ):
                return
            del self._tileZoomFinders[layer_id]
            finder.deleteLater()
            self._tileZooms[layer_id] = (key, zoom)
            self._previewLayersTimer.start()

        finder.found.connect(found)
        finder.start()

    def _drop_unused_tile_copies(self, drawn):
        for source_id, (_zoom, copy) in list(self._previewTileCopies.items()):
            if copy not in drawn:
                del self._previewTileCopies[source_id]
                copy.deleteLater()
                self._unwatch_tile_source(source_id)

    def _watch_tile_source(self, layer):
        """A style change of the source is copied on the next update."""

        if layer.id() in self._tileCopyWatches:
            return

        def changed(*_args, layer_id=layer.id()):
            entry = self._previewTileCopies.pop(layer_id, None)
            if entry is not None:
                QTimer.singleShot(0, entry[1].deleteLater)
            self._previewLayersTimer.start()

        layer.styleChanged.connect(changed)
        self._tileCopyWatches[layer.id()] = (layer, changed)

    def _unwatch_tile_source(self, layer_id):
        layer, slot = self._tileCopyWatches.pop(layer_id, (None, None))
        if layer is not None and not sip.isdeleted(layer):
            try:
                layer.styleChanged.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    def _update_scale_suspension(self):
        """Make the plugin's temporary changes to the project layers only
        while this window is in front of the QGIS main window: the
        layer-panel on/off choices of the preview-layer buttons and the
        lifted scale limits. Behind it, the project is as the user left it.
        Going to another application changes nothing."""

        if not self._alive():
            return
        in_front = self._exportStarting or self._in_front_of_main_window()
        managing = self._in_management()
        for button, in_use in self._visibility_buttons():
            button.setApplied(in_front and (in_use or managing))
        if in_front:
            self._scaleSuspender.suspend(self._previewSourceLayers)
        else:
            self._scaleSuspender.restore()

    def _focus_window_changed(self, *args):
        del args
        if self._alive():
            QTimer.singleShot(0, self._update_scale_suspension)

    def _alive(self):
        """False once this window, or its preview, has been deleted (a
        project signal can still reach a window that is going away)."""

        if sip.isdeleted(self):
            return False
        canvas = getattr(self, "previewCanvas", None)
        return canvas is not None and not sip.isdeleted(canvas)

    def _in_front_of_main_window(self):
        """Whether this window is in front of the QGIS main window.

        Only these two windows decide it: this window (or one of its own
        dialogs) being active puts it in front, the QGIS main window (or one
        of its windows and dialogs) being active puts it behind. Anything
        else keeps the last answer: another application, a native file
        dialog, or no active window at all.
        """

        if not self.isVisible() or self.isMinimized():
            self._lastInFront = False
            return False
        active = QApplication.activeWindow()
        if active is self or (
            active is not None and self.isAncestorOf(active)
        ):
            self._lastInFront = True
        else:
            main = self.iface.mainWindow() if self.iface is not None else None
            if (
                main is not None
                and active is not None
                and (active is main or main.isAncestorOf(active))
            ):
                self._lastInFront = False
        return self._lastInFront

    def _visibility_buttons(self):
        """(button, used outside analysis management)"""

        return (
            (self.overlayVisibilityButton, True),
            (self.baseVisibilityButton, True),
        ) + tuple(
            (button, False)
            for button in self.managementPanel.optionalVisibilityButtons()
        )

    def _begin_export(self):
        """Before an export takes the preview's layers.

        The save dialog may have just had the focus (a native file dialog is
        not one of this window's own), so the temporary on/off choices and
        scale lifting were taken out and, for example, a base map turned on
        only by its button had left the preview. Put them in again and take
        the layers now; ``_end_export`` goes back to following the focus.
        """

        self._exportStarting = True
        self._update_scale_suspension()
        self._previewLayersTimer.stop()
        self._update_preview_layers()

    def _end_export(self):
        self._exportStarting = False
        QTimer.singleShot(0, self._update_scale_suspension)

    def _sync_main_from_preview(self, *args):
        """The QGIS main map to the preview's centre and scale: the other
        way round from _sync_preview_from_main,
        which matches the preview canvas's scale to the main map's."""

        del args
        centre = self.previewCanvas.center()
        source_crs = self.previewCanvas.mapSettings().destinationCrs()
        destination_crs = self.mainCanvas.mapSettings().destinationCrs()
        if (
            source_crs.isValid()
            and destination_crs.isValid()
            and source_crs != destination_crs
        ):
            try:
                centre = QgsCoordinateTransform(
                    source_crs,
                    destination_crs,
                    QgsProject.instance().transformContext(),
                ).transform(centre)
            except QgsCsException:
                return
        scale = self.previewCanvas.scale()
        self.mainCanvas.setCenter(centre)
        if scale > 0:
            self.mainCanvas.zoomScale(scale)
        self.mainCanvas.refresh()

    def _sync_preview_from_main(self, *args):
        del args
        settings = self.mainCanvas.mapSettings()
        destination_crs = settings.destinationCrs()
        if destination_crs.isValid():
            self.previewCanvas.setDestinationCrs(destination_crs)
        # Preserve the main canvas map-units-per-pixel. Explicitly setting the
        # portrait extent is reliable even before a base map has rendered,
        # whereas zoomScale() can remain at the canvas default in that state.
        centre = self.mainCanvas.center()
        map_units_per_pixel = settings.mapUnitsPerPixel()
        half_width = (
            map_units_per_pixel * max(1, self.previewCanvas.width()) / 2.0
        )
        half_height = (
            map_units_per_pixel * max(1, self.previewCanvas.height()) / 2.0
        )
        scale = self.mainCanvas.scale()
        preview_extent = QgsRectangle(
            centre.x() - half_width,
            centre.y() - half_height,
            centre.x() + half_width,
            centre.y() + half_height,
        )
        self._sync_paper_magnification()
        self._set_preview_extent(preview_extent)
        # Canvas frame pixels can make the first estimate differ slightly.
        # Correct once using QGIS's own computed scale while keeping the
        # centre.
        preview_scale = self.previewCanvas.scale()
        if scale > 0 and preview_scale > 0:
            correction = scale / preview_scale
            half_width *= correction
            half_height *= correction
            self._set_preview_extent(
                QgsRectangle(
                    centre.x() - half_width,
                    centre.y() - half_height,
                    centre.x() + half_width,
                    centre.y() + half_height,
                )
            )
        self._previewInitialized = True
        self._stablePreviewExtent = QgsRectangle(self.previewCanvas.extent())
        self.previewCanvas.refresh()
        self._refresh_preview_polygon()

    def _queue_main_crs_sync(self, *args):
        del args
        # QGIS may still be updating the main canvas extent when it emits the
        # CRS signal. Read the completed view on the next event-loop pass.
        QTimer.singleShot(0, self._sync_preview_crs_from_main)

    def _sync_preview_crs_from_main(self):
        if (
            not self.isVisible()
            or not self._previewInitialized
            or self._pendingManagement
            or self._terrainWorker is not None
        ):
            return
        main_crs = self.mainCanvas.mapSettings().destinationCrs()
        preview_crs = self.previewCanvas.mapSettings().destinationCrs()
        if main_crs.isValid() and main_crs != preview_crs:
            if self._in_management():
                self._exit_management()
                QTimer.singleShot(0, self._offer_previous_analysis)
                return
            self._sync_preview_from_main()

    def _restore_preview_and_sync_crs(self, state):
        self._restore_preview_view(state)
        self._sync_preview_crs_from_main()

    def _preview_paper_scale(self):
        """The scale on the paper the preview stands for."""
        scale = self.previewCanvas.scale()
        desired = getattr(self, "_desiredMagnification", None)
        actual = self.previewCanvas.magnificationFactor()
        if desired and actual > 0:
            # The scale is proportional to the magnification; correct for a
            # magnification QGIS could not go down to.
            scale *= desired / actual
        return scale

    def _update_preview_status(self, *args):
        del args
        scale = self._preview_paper_scale()
        if scale > 0:
            box = self.previewScaleCombo
            # QgsScaleComboBox.setScale clears the box's focus (QGIS's own
            # scale box hands the keys back to the map; measured with QGIS
            # 4.2, signals blocked): keep it when the box had it.
            focused = box.hasFocus() or box.lineEdit().hasFocus()
            box.blockSignals(True)
            box.setScale(scale)
            # Written 1:3,042, and as wide as that text: the box grows and
            # shrinks with it.
            text = "1:{:,.0f}".format(scale)
            box.lineEdit().setText(text)
            box.blockSignals(False)
            self.previewManagedScaleLabel.setText(text)
            if focused:
                box.setFocus(Qt.FocusReason.OtherFocusReason)
            extra = getattr(self, "_scaleBoxExtra", None)
            if extra:
                box.setFixedWidth(
                    box.fontMetrics().horizontalAdvance(text) + extra
                )
                self._place_scale_text(box)
        if self._in_management():
            # The scale only, in the same place (no area).
            self.previewStatusLabel.setText("")
            return
        area = _extent_area_m2(
            self.previewCanvas.extent(),
            self.previewCanvas.mapSettings().destinationCrs(),
        )
        self.previewStatusLabel.setText(
            # "In view": the preview's area, not the sheet's (a print layout
            # puts the map in a frame smaller than its sheet).
            tr("Area in view {}", "表示面積 {}").format(_area_text(area))
            if area
            else ""
        )

    def _place_scale_text(self, box):
        """The management stand-in as large as the box, its text in the
        box's text field rectangle (from the style, as QComboBox places its
        line edit; the box may be hidden), so 1:… stands where the box
        shows it."""
        height = max(box.sizeHint().height(), box.height())
        option = QStyleOptionComboBox()
        box.initStyleOption(option)
        option.rect = QRect(0, 0, box.width(), height)
        field = box.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            box,
        )
        self.previewManagedScale.setFixedSize(box.width(), height)
        self.previewManagedScaleLabel.setGeometry(field)

    def _preview_scale_chosen(self, scale):
        """A scale chosen in the box: the same centre at that paper scale."""
        if self._in_management() or not scale or scale <= 0:
            return
        for _attempt in range(2):
            # The second pass corrects for the canvas frame's pixels, as
            # with the main map's scale (_sync_preview_from_main).
            current = self._preview_paper_scale()
            if current <= 0:
                return
            if abs(current - scale) <= scale * 1e-4:
                break
            extent = QgsRectangle(self.previewCanvas.extent())
            extent.scale(scale / current)
            self._set_preview_extent(extent)
        self._stablePreviewExtent = QgsRectangle(self.previewCanvas.extent())
        self.previewCanvas.refresh()
        self._refresh_preview_polygon()
        self._update_preview_status()
        # The tile layers' zoom follows the new scale.
        self._previewLayersTimer.start()
        # The scale was chosen in the box, and QGIS's box let go of the
        # focus as it took the scale (before this ran): give it back, so
        # the arrow keys go on choosing.
        self.previewScaleCombo.setFocus(Qt.FocusReason.OtherFocusReason)

    def _restore_preview_view(self, state):
        crs = QgsCoordinateReferenceSystem(state.get("preview_crs", ""))
        if crs.isValid():
            self.previewCanvas.setDestinationCrs(crs)
        extent_values = state.get("preview_extent")
        if extent_values and len(extent_values) == 4:
            extent = QgsRectangle(*extent_values)
            if not extent.isEmpty():
                self._sync_paper_magnification()
                self._set_preview_extent(extent)
                self._stablePreviewExtent = QgsRectangle(extent)
                self.previewCanvas.refresh()
                self._refresh_preview_polygon()
        else:
            # Compatibility with state captured before extent preservation was
            # introduced.
            centre = state.get("preview_center")
            scale = state.get("preview_scale", 0)
            if centre and scale > 0:
                self._sync_paper_magnification()
                self.previewCanvas.setCenter(QgsPointXY(centre[0], centre[1]))
                self.previewCanvas.zoomScale(scale)
                self._stablePreviewExtent = QgsRectangle(
                    self.previewCanvas.extent()
                )
                self.previewCanvas.refresh()
                self._refresh_preview_polygon()
        self._previewInitialized = True

    def _preview_view_state(self):
        centre = self.previewCanvas.center()
        extent = self._stablePreviewExtent or self.previewCanvas.extent()
        crs = self.previewCanvas.mapSettings().destinationCrs()
        return {
            "preview_center": (centre.x(), centre.y()),
            "preview_scale": self.previewCanvas.scale(),
            "preview_extent": (
                extent.xMinimum(),
                extent.yMinimum(),
                extent.xMaximum(),
                extent.yMaximum(),
            ),
            "preview_crs": crs.authid() or crs.toWkt(),
        }

    def _aoi_layer_changed(self, layer):
        if self._previewAoiLayer is not None:
            try:
                self._previewAoiLayer.selectionChanged.disconnect(
                    self._refresh_preview_polygon
                )
            except (TypeError, RuntimeError):
                pass
        self._previewAoiLayer = layer
        if self._previewAoiLayer is not None:
            self._previewAoiLayer.selectionChanged.connect(
                self._refresh_preview_polygon
            )
        self.previewSelectTool.setLayer(layer)
        if (
            layer is None
            and self.previewCanvas.mapTool() is self.previewSelectTool
        ):
            self._activate_map_navigation()
        self._update_preview_selection_controls()
        self._update_preview_layers()

    def _update_analysis_guide(self):
        """The preview guide before an analysis (the preview is the paper).

        Map-extent area: the central 3/5 frame; polygon area: lines cutting
        the sheet into four. None while an analysis is being managed.
        """

        kind = (
            PreviewAnalysisGuide.FRAME
            if self.mapExtentAreaRadio.isChecked()
            else PreviewAnalysisGuide.QUARTERS
        )
        self.previewFrame.setAnalysisGuideVisible(
            not self._in_management(), kind
        )

    def _area_mode_changed(self, *args):
        del args
        use_polygon = self.polygonAreaRadio.isChecked()
        if not use_polygon:
            # No centre snap with the preview extent (_centre_snap_event).
            self._snapMarker.hide()
        self.aoiLayerCombo.setEnabled(use_polygon)
        self.selectedOnlyCheck.setEnabled(use_polygon)
        self._update_watershed_option()
        self._update_analysis_guide()
        if (
            not use_polygon
            and self.previewCanvas.mapTool() is self.previewSelectTool
        ):
            self._activate_map_navigation()
        self._update_preview_selection_controls()
        self._update_preview_layers()

    def _clear_area_selection_for_extent(self, *args):
        ('Switching to the preview extent: keep the layer, drop its '
         'selection.')

        del args
        layer = self.aoiLayerCombo.currentLayer()
        if (
            self.mapExtentAreaRadio.isChecked()
            and layer is not None
            and layer.selectedFeatureCount() > 0
        ):
            layer.removeSelection()

    def _activate_map_navigation(self, *args):
        del args
        self.previewCanvas.setMapTool(self.previewPanTool)
        self.mapNavigationButton.setChecked(True)

    def _activate_polygon_selection(self, *args):
        del args
        if self.mapExtentAreaRadio.isChecked() or self._in_management():
            self._activate_map_navigation()
            return
        layer = self.aoiLayerCombo.currentLayer()
        if layer is None:
            self._activate_map_navigation()
            return
        self.previewSelectTool.setLayer(layer)
        self.previewCanvas.setMapTool(self.previewSelectTool)
        self.polygonSelectButton.setChecked(True)

    def _select_preview_polygon(self, feature, modifiers=None):
        feature_id = feature.id() if hasattr(feature, "id") else int(feature)
        self._select_preview_polygons([feature_id], modifiers)

    def _select_preview_polygons(self, feature_ids, modifiers=None):
        layer = self.aoiLayerCombo.currentLayer()
        if layer is None:
            return
        feature_ids = set(feature_ids)
        if modifiers is None:
            modifiers = QApplication.keyboardModifiers()
        selected_ids = set(layer.selectedFeatureIds())
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            selected_in_range = selected_ids & feature_ids
            if selected_in_range:
                # QGIS range-toggle semantics: if the range contains selected
                # features, remove those only. Never invert selected and
                # unselected features together.
                layer.selectByIds(sorted(selected_ids - selected_in_range))
            else:
                layer.selectByIds(sorted(selected_ids | feature_ids))
        elif modifiers & Qt.KeyboardModifier.ShiftModifier:
            layer.selectByIds(sorted(selected_ids | feature_ids))
        else:
            layer.selectByIds(sorted(feature_ids))

    def _clear_polygon_selection(self, *args):
        del args
        layer = self.aoiLayerCombo.currentLayer()
        if layer is not None:
            layer.removeSelection()

    def _update_preview_selection_controls(self):
        layer = self.aoiLayerCombo.currentLayer()
        has_layer = self.polygonAreaRadio.isChecked() and layer is not None
        self.polygonSelectButton.setEnabled(has_layer)
        self.clearSelectionButton.setEnabled(
            has_layer and layer.selectedFeatureCount() > 0
        )

    def _refresh_preview_polygon(self, *args):
        del args
        self.previewRubber.reset(Qgis.GeometryType.Polygon)
        if self._in_management():
            # The analysis area is the whole fixed view; no AOI outline.
            self.previewCanvas.refresh()
            return
        if self.mapExtentAreaRadio.isChecked():
            self._update_preview_selection_controls()
            self.previewCanvas.refresh()
            return
        layer = self.aoiLayerCombo.currentLayer()
        if layer is None:
            self._update_preview_selection_controls()
            return

        destination_crs = self.previewCanvas.mapSettings().destinationCrs()
        transform = None
        if (
            layer.crs().isValid()
            and destination_crs.isValid()
            and layer.crs() != destination_crs
        ):
            transform = QgsCoordinateTransform(
                layer.crs(),
                destination_crs,
                QgsProject.instance().transformContext(),
            )

        request = QgsFeatureRequest()
        request.setNoAttributes()
        if self.selectedOnlyCheck.isChecked():
            features = layer.getSelectedFeatures(request)
        else:
            # All features are used: outline only those in view (the outline
            # is for the preview), so a large layer does not stall QGIS.
            view = self.previewCanvas.extent()
            if transform is not None:
                try:
                    view = transform.transformBoundingBox(
                        view, Qgis.TransformDirection.Reverse
                    )
                except QgsCsException:
                    view = None
            if view is not None and not view.isEmpty():
                request.setFilterRect(view)
            features = layer.getFeatures(request)

        geometries = []
        for feature in features:
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            geometry = QgsGeometry(geometry)
            if transform is not None:
                try:
                    geometry.transform(transform)
                except QgsCsException:
                    continue
            geometries.append(geometry)
        # One update of the outline, not one per feature: added one by one,
        # the time grew with the square of the count (a 146,920 polygon
        # forest plan stalled QGIS); set at once, all of them took about
        # 1.3 s to read and place (Linux).
        if geometries:
            self.previewRubber.setToGeometry(
                QgsGeometry.collectGeometry(geometries), None
            )
        self.previewCanvas.refresh()
        self._update_preview_selection_controls()

    def _selected_only_toggled(self, checked):
        """Selected features only on/off. Turned off, the selection is cleared
        (it is the project layer's selection), as all features are used."""

        if not checked:
            layer = self.aoiLayerCombo.currentLayer()
            if layer is not None and layer.selectedFeatureCount() > 0:
                layer.removeSelection()
        self._refresh_preview_polygon()

    def _queue_outline_for_view(self, *args):
        ('The preview moved: outline the features now in view '
         '(all-features mode).')

        del args
        if (
            self.polygonAreaRadio.isChecked()
            and not self.selectedOnlyCheck.isChecked()
            and not self._in_management()
        ):
            self._outlineTimer.start()

    def _dem_source_changed(self, *args):
        del args
        key = self._dem_source_key()
        local = key == "local"
        kept = key == "qlae_folder"
        self.localDemLabel.setVisible(local or kept)
        self.localDemRow.setVisible(local or kept)
        self.localDemLabel.setText(
            tr("Data", "データ") if kept else tr("File", "ファイル")
        )
        for widget in (
            self.localDemCombo,
            self.localDemBrowseButton,
            self.localDemFitButton,
        ):
            widget.setVisible(not kept)
        self.keptSourceCombo.setVisible(kept)
        if kept:
            self._refresh_kept_sources()
        if hasattr(self, "localDemRubber"):
            self._update_local_dem_footprint()
        note = _dem_source_note(key)
        if kept and not dem_store.chosen_folder():
            note = tr(
                "Choose a folder using the Advanced settings icon\n"
                "to the right of Region.",
                "「地域」欄の右側の詳細設定アイコンから\n"
                "保存場所を選んでください。",
            )
        elif kept and self.keptSourceCombo.count() == 0:
            note = tr(
                "The folder holds no kept DEM tiles yet.",
                "保存場所に、まだDEMのタイルがありません。",
            )
        if not key:
            note = tr("Choose a source.", "取得元を選んでください。")
        elif not self._dem_source_available():
            # Why it is unavailable (outside the region, or no LERC support).
            item = self.demSourceCombo.model().item(
                self.demSourceCombo.currentIndex()
            )
            note = item.toolTip() if item is not None else note
        self.demSourceNote.setText(note)
        self._update_region_label()
        if hasattr(self, "regionalCheck"):
            self._update_regional_option()
        # Remember the source before this change, to go back to it when the
        # Terrarium notice is not accepted.
        self._demSourceBeforeChange = getattr(self, "_demSourceCurrent", None)
        self._demSourceCurrent = key

    def _confirm_terrarium(self):
        ('Ask the user to accept the Terrarium notice. Return whether '
         'accepted.')

        if QgsSettings().value(TERRARIUM_NOTICE_HIDDEN_KEY, False, type=bool):
            return True
        # The standard message box: icon, text, informative text, and the
        # "don't show again" check box at the left of the button row.
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("AWS Terrarium", "AWS Terrarium"))
        box.setText(
            tr(
                "The resolution of the source data differs by region.",
                "提供地域によって元データの解像度が異なります。",
            )
        )
        box.setInformativeText(
            tr(
                ('In some regions it may not give the result you need, so '
                 'use it with care.'),
                "求める結果が得られない地域もあるため、注意して使用してください。",
            )
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Ok)
        hide_next = QCheckBox(
            tr("Don't show this again", "次回から表示しない"), box
        )
        box.setCheckBox(hide_next)
        _keep_message_lines(box)
        if box.exec() != QMessageBox.StandardButton.Ok:
            return False
        if hide_next.isChecked():
            QgsSettings().setValue(TERRARIUM_NOTICE_HIDDEN_KEY, True)
        return True

    def _confirm_wms_export(self):
        """Before an export: warn about plain WMS layers in the preview.

        Some WMS servers limit the image size of one request (WIDTH/HEIGHT).
        QGIS splits large requests by the limit the server announces, or
        2000 pixels; a smaller limit the server does not announce makes the
        layer drop out of the output while the export still succeeds. QGIS's
        layout designer warns the same way. XYZ and WMTS tiles are fetched
        tile by tile and are not affected. Returns whether to go on.
        """

        names = [
            layer.name()
            for layer in self._previewSourceLayers
            if _is_plain_wms(layer)
        ]
        if not names or QgsSettings().value(
            WMS_EXPORT_NOTICE_HIDDEN_KEY, False, type=bool
        ):
            return True
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(
            tr(
                "WMS layers in the preview",
                "プレビューにWMSレイヤーがあります",
            )
        )
        box.setText(
            tr(
                "Some WMS servers limit the image size of one request.",
                "WMSサーバーの中には、1回の要求で返せる画像の大きさに上限があるものがあります。",
            )
        )
        box.setInformativeText(
            tr(
                "Beyond the limit the layer is left out of the output:\n{}",
                "上限を超えると、そのレイヤーは出力に入りません：\n{}",
            ).format("\n".join(names))
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Ok)
        hide_next = QCheckBox(
            tr("Don't show this again", "次回から表示しない"), box
        )
        box.setCheckBox(hide_next)
        _keep_message_lines(box)
        if box.exec() != QMessageBox.StandardButton.Ok:
            return False
        if hide_next.isChecked():
            QgsSettings().setValue(WMS_EXPORT_NOTICE_HIDDEN_KEY, True)
        return True

    def _field_crs_suggestion(self):
        """When the preview is in a Mercator CRS (Web Mercator EPSG:3857 and
        the like): the CRS to suggest for a field map, as text; else "".

        Mercator's units shrink on the ground with the latitude (about 0.82
        in Japan, 0.62 in the Netherlands), so a GeoPDF in it does not give
        true distances; Maps4QGIS corrects its 3D at the map's centre only.
        """

        crs = self.previewCanvas.mapSettings().destinationCrs()
        if not crs.isValid():
            return ""
        try:
            acronym = crs.projectionAcronym()
        except AttributeError:
            acronym = ""
        if acronym != "merc" and crs.authid() not in MERCATOR_AUTHIDS:
            return ""
        centre = self._preview_center84()
        if centre is None:
            return ""
        lon, lat = centre
        if 122.0 <= lon <= 154.5 and 20.0 <= lat <= 46.5:
            return tr(
                "the place's JGD2011 Japan Plane Rectangular CS",
                "その場所の平面直角座標系（JGD2011）",
            )
        zone = min(60, max(1, int((lon + 180.0) // 6) + 1))
        epsg = (32600 if lat >= 0 else 32700) + zone
        return tr(
            "UTM zone {}{} (EPSG:{})",
            "UTM ゾーン {}{}（EPSG:{}）",
        ).format(zone, "N" if lat >= 0 else "S", epsg)

    def _confirm_field_crs(self):
        """Before a GeoPDF (an export, or one for Maps4QGIS): when the
        preview is in a Mercator CRS, suggest a CRS for a field map. Returns
        whether to go on."""

        suggestion = self._field_crs_suggestion()
        if not suggestion or QgsSettings().value(
            FIELD_CRS_NOTICE_HIDDEN_KEY, False, type=bool
        ):
            return True
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(
            tr("The preview is in Mercator", "プレビューがメルカトルです")
        )
        box.setText(
            tr(
                "The preview is in Mercator ({}).",
                "プレビューの座標系がメルカトル（{}）です。",
            ).format(
                self.previewCanvas.mapSettings().destinationCrs().authid()
            )
        )
        box.setInformativeText(
            tr(
                "Distances on the map are longer than on the ground.\n"
                "About 1.2 times in Japan, 1.6 times at 52° north.\n"
                "For the field, {} is recommended.\n"
                "Change the project's CRS and get it into the preview again.",
                "地図の上の距離が、地上より長くなります。\n"
                "日本で約1.2倍、北緯52°で約1.6倍です。\n"
                "現地用には、{}を勧めます。\n"
                "プロジェクトの座標系を変え、プレビューに取り直してください。",
            ).format(suggestion)
        )
        make = box.addButton(
            tr("Make it as it is", "このまま作る"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(make)
        hide_next = QCheckBox(
            tr("Don't show this again", "次回から表示しない"), box
        )
        box.setCheckBox(hide_next)
        _keep_message_lines(box)
        box.exec()
        if box.clickedButton() is not make:
            return False
        if hide_next.isChecked():
            QgsSettings().setValue(FIELD_CRS_NOTICE_HIDDEN_KEY, True)
        return True

    def _dem_source_activated(self, *args):
        """The user chose a DEM source in the combo."""

        del args
        key = self._dem_source_key() or ""
        previous = getattr(self, "_demSourceBeforeChange", None) or ""
        # Asked when Terrarium is chosen, not when moving between its zooms.
        if (
            key.startswith("terrarium:")
            and not previous.startswith("terrarium:")
            and not self._confirm_terrarium()
        ):
            self._set_dem_source(previous or None)
            return
        if self._dem_source_key() == "local":
            # Open the directory chooser after the source list has closed.
            self.resultEdit.setPlainText(
                tr(
                    "Local was chosen as the DEM source.\nChoose a folder "
                    "with DEM files, then choose a file from the list. "
                    "\u2026 chooses the folder again.",
                    "データの取得元にローカルが選択されました。\nDEMファイルの"
                    "フォルダを選び、一覧からファイルを選んでください。"
                    "「…」でフォルダを選び直せます。",
                )
            )
            QTimer.singleShot(0, self._choose_local_dem_directory)
        elif key == "qlae_folder":
            if dem_store.fit_preview_on_choice():
                self._fit_preview_to_kept_dem()
            self._show_kept_source_status()
        elif key:
            label = self.demSourceCombo.currentData(_DEM_LABEL_ROLE) or key
            message = tr(
                "DEM source selected: {}\nSet the analysis area and run "
                "the analysis.",
                "DEM取得元を選択しました：{}\n解析範囲を決めて、解析を実行して"
                "ください。",
            ).format(label)
            note = _dem_source_note(key)
            if note:
                message += "\n" + note
            self.resultEdit.setPlainText(message)
        self._fit_preview_to_local_dem()

    def _populate_local_dem_combo(self):
        """List supported files directly inside the selected directory."""

        paths = []
        if self._localDemDirectory:
            with os.scandir(self._localDemDirectory) as entries:
                paths = [
                    entry.path for entry in entries
                    if entry.is_file()
                    and os.path.splitext(entry.name)[1].lower()
                    in _LOCAL_DEM_EXTENSIONS
                ]
        paths.sort(key=lambda path: os.path.basename(path).casefold())
        self.localDemCombo.blockSignals(True)
        self.localDemCombo.clear()
        for path in paths:
            self.localDemCombo.addItem(os.path.basename(path), path)
            self.localDemCombo.setItemData(
                self.localDemCombo.count() - 1,
                path,
                Qt.ItemDataRole.ToolTipRole,
            )
        self.localDemCombo.setCurrentIndex(-1)
        self.localDemCombo.setPlaceholderText(
            tr("Choose a file", "ファイルを選択")
            if self._localDemDirectory else
            tr("Choose a folder", "フォルダを選択")
        )
        self.localDemCombo.blockSignals(False)
        return len(paths)

    def _sync_local_dem_combo(self):
        path = self._localDemPath
        for index in range(self.localDemCombo.count() - 1, -1, -1):
            candidate = self.localDemCombo.itemData(index)
            if (
                candidate != path
                and os.path.dirname(candidate) != self._localDemDirectory
            ):
                self.localDemCombo.removeItem(index)
        index = self.localDemCombo.findData(path) if path else -1
        if path and index < 0:
            # Converted DEMs live beside the QGIS project, outside the
            # selected source folder. Keep the folder's candidates visible.
            index = self.localDemCombo.count()
            self.localDemCombo.addItem(os.path.basename(path), path)
            self.localDemCombo.setItemData(
                index, path, Qt.ItemDataRole.ToolTipRole
            )
        self.localDemCombo.setCurrentIndex(index)
        self.localDemCombo.setToolTip(path or self._localDemDirectory)

    def _choose_local_dem_directory(self, *args):
        del args
        settings = QgsSettings()
        start = (
            self._localDemDirectory
            or settings.value("qlae/local_dem_dir", "", type=str)
        )
        directory = QFileDialog.getExistingDirectory(
            self,
            tr("Choose a local DEM folder", "ローカルDEMのフォルダを選択"),
            start,
        )
        if not directory:
            return
        previous = self._localDemPath
        previous_directory = self._localDemDirectory
        self._localDemDirectory = directory
        try:
            count = self._populate_local_dem_combo()
        except OSError as error:
            self._localDemDirectory = previous_directory
            self.resultEdit.setPlainText(str(error))
            return
        settings.setValue("qlae/local_dem_dir", directory)
        if previous and self.localDemCombo.findData(previous) >= 0:
            self._set_local_dem(previous, self._localDemInfo)
        else:
            self._set_local_dem("", None)
        extensions = " ".join("*" + ext for ext in _LOCAL_DEM_EXTENSIONS)
        self.resultEdit.setPlainText(
            tr(
                "Folder selected: {}\nChoose a DEM file from the list "
                "({} files). Supported extensions: {}\nCheck that it is "
                "an elevation raster; other single-band rasters such as "
                "slope cannot be told apart.",
                "フォルダを選択しました：{}\n一覧からDEMファイルを選んでください"
                "（{}件）。対応する拡張子：{}\n標高のラスタか確認してください。"
                "傾斜などの1バンドのラスタは見分けられません。",
            ).format(directory, count, extensions)
        )

    def _choose_local_dem_candidate(self, index):
        path = self.localDemCombo.itemData(index)
        if not path:
            return
        if local_convert.is_cad(path) or local_convert.raster_without_position(
            path
        ):
            # No place on the earth: converted with a coordinate system the
            # user picks, then compared with a network DEM.
            self._start_conversion(path)
            self._sync_local_dem_combo()
            return
        info, reason = _inspect_local_dem(path)
        if info is None:
            # Keep the previous file; say why this one was not taken.
            self._sync_local_dem_combo()
            self.resultEdit.setPlainText(
                tr(
                    "This file cannot be used as a DEM: {}\n{}",
                    "このファイルはDEMとして使えません：{}\n{}",
                ).format(os.path.basename(path), reason)
            )
            return
        self._set_local_dem(path, info)
        text = tr(
            "Local DEM file loaded: {}\nCheck that it is an elevation raster; "
            "other single-band rasters such as slope cannot be told apart.",
            "ローカルDEMファイルを読み込みました：{}\n標高のラスタか確認してください。"
            "傾斜などの1バンドのラスタは見分けられません。",
        ).format(os.path.basename(path))
        if not self._fit_preview_to_local_dem():
            text += "\n\n" + _off_earth_text(converted=False)
        self.resultEdit.setPlainText(text)

    def _refit_preview_to_local_dem(self, *args):
        del args
        if not self._fit_preview_to_local_dem():
            self.resultEdit.setPlainText(_off_earth_text(converted=False))

    def _set_local_dem(self, path, info=None):
        self._localDemPath = path or ""
        self._localDemInfo = info
        self.localDemFitButton.setEnabled(bool(info))
        if path and not self._localDemDirectory:
            self._localDemDirectory = os.path.dirname(path)
            try:
                self._populate_local_dem_combo()
            except OSError:
                pass
        self._sync_local_dem_combo()
        self._update_local_dem_footprint()

    def _visible_coverage_keys(self):
        """Regional grids that may have data in the current preview."""
        bbox84 = self._preview_bbox84()
        if bbox84 is None:
            return ()
        near_country = {}
        keys = []
        for key in coverage.KEYS:
            if not dem_sources.overlaps(
                dem_sources.region_for(key), bbox84
            ):
                continue
            code = dem_sources.country_for(key)
            if code:
                if code not in near_country:
                    near_country[code] = world_country.touches_country(
                        code, bbox84
                    )
                if near_country[code] is False:
                    continue
            if key == "linz_dem" and not remote_dem.gdal_has_lerc():
                continue
            keys.append(key)
        return tuple(keys)

    def _update_local_dem_footprint(self):
        """The regional sources' coverage in view, whichever source is
        chosen: the mesh follows the view only, not the choice (a choice
        that changed it could not be undone but by leaving the region).
        A chosen regional source adds the outline of its region. A local
        DEM or the QLAE folder shows its own footprint instead."""

        self.localDemRubber.reset(Qgis.GeometryType.Polygon)
        self.regionRubber.reset(Qgis.GeometryType.Line)
        key = self._dem_source_key() or ""
        if key not in ("local", "qlae_folder"):
            if self._in_management():
                return
            found = self._coverageView.overview(
                self._visible_coverage_keys(), self.previewCanvas
            )
            if found is not None:
                self.localDemRubber.setToGeometry(*found)
            if key in coverage.KEYS or key in REGION_KEYS:
                region = self._coverageView.region(key)
                if region is not None:
                    area, crs = region
                    self.regionRubber.setToGeometry(
                        QgsGeometry(area.constGet().boundary()), crs
                    )
                self._coverageView.check_if_due(key)
            return
        if key == "qlae_folder":
            # The area the kept tiles cover, with the same mesh.
            found = None if self._in_management() else self._kept_footprint()
            if found is not None:
                self.localDemRubber.setToGeometry(*found)
            return
        info = getattr(self, "_localDemInfo", None)
        if (
            not info
            or not info.get("footprint_wkt")
            or self._dem_source_key() != "local"
            or self._in_management()
        ):
            return
        geometry = QgsGeometry.fromWkt(info["footprint_wkt"])
        crs = QgsCoordinateReferenceSystem.fromWkt(info["crs_wkt"])
        if geometry.isNull() or not crs.isValid():
            return
        self.localDemRubber.setToGeometry(geometry, crs)

    def _update_coverage_mesh(self, *args):
        """Redraw coverage after an analysis may have changed its grid."""
        del args
        # Every source: the mesh shows all regional sources in view.
        # The mesh is cut to the view; the region outline is drawn whole.
        self._update_local_dem_footprint()

    def _coverage_changed(self, key, taken):
        """A source's coverage was brought up to date in the background
        (or where its kept tiles hold heights was worked out)."""
        # The QLAE folder's footprint is read again.
        self._keptFootprint = None
        # _refresh_dem_source_availability redraws the mesh of the regional
        # sources in view.
        self._refresh_dem_source_availability()
        if getattr(self, "_coverageAsked", None) == key:
            self._coverageAsked = None
            text = tr(
                *sources.get(key).get(
                    "updated",
                    (
                        "The coverage mesh is up to date.",
                        "範囲の網目を更新しました。",
                    ),
                )
            )
            if taken >= 0:
                text += tr(
                    " (about {:,} new tiles)", "（新しいタイル 約{:,}枚）"
                ).format(taken)
            self.resultEdit.setPlainText(text)

    def _coverage_new_tiles(self, key, count):
        """France has new tiles, or Bavaria a newer list: the Status section
        asks whether to fetch them, in the words of the source's country
        file (only a count or a date was read; fetching takes a while on a
        slow line)."""
        if self._dem_source_key() != key:
            return
        self._coverageAsked = key
        text = sources.get(key).get("ask_update")
        if not text:
            return
        # count: France, the new tiles (about a second for each thousand to
        # read); Bavaria, the list's size (sent compressed, about a fifth).
        self.resultEdit.setHtml(
            tr(*text).format(
                count=count,
                seconds=max(5, int(round(count / 1000.0)) + 5),
                mb=max(1, int(round(count / 5e6))),
            )
        )

    def _coverage_failed(self, key):
        if getattr(self, "_coverageAsked", None) == key:
            self._coverageAsked = None
            self.resultEdit.setPlainText(
                tr(
                    'The coverage mesh could not be updated (no answer '
                    'from the service). '
                    "It is asked again later.",
                    "範囲の網目を更新できませんでした（サービスから応答がありません）。"
                    "あとでまた確認します。",
                )
            )

    def _status_link_clicked(self, url):
        """A link in the Status section (the coverage update)."""
        target = url.toString()
        if target == "qlae:coverage-update" and getattr(
            self, "_coverageAsked", None
        ):
            self._coverageView.update(self._coverageAsked)
            self.resultEdit.setPlainText(
                tr(
                    "Updating the coverage mesh in the background...",
                    "範囲の網目を裏で更新しています…",
                )
            )
        elif target == "qlae:coverage-later":
            self._coverageAsked = None
            self.resultEdit.clear()

    def _fit_preview_to_local_dem(self, *args):
        """Fit the area of the local DEM that holds values, centred.

        The whole valid area fits inside the A-series preview; the limiting
        side (width or height) touches the frame. A DEM whose coordinates are
        not a place on the earth in its CRS (mm read as metres, a wrong
        coordinate system) is not fitted: the preview would go off the earth,
        where tile maps become very heavy. Returns False then, else True.
        """

        del args
        if self._in_management() or self._dem_source_key() != "local":
            return True
        info = getattr(self, "_localDemInfo", None)
        if not info:
            return True
        source_crs = QgsCoordinateReferenceSystem.fromWkt(info["crs_wkt"])
        return self._fit_preview_to_dem_extent(
            info["valid_extent"], source_crs
        )

    def _fit_preview_to_kept_dem(self):
        """Fit all kept tiles of the selected QLAE folder data source."""

        if self._in_management() or self._dem_source_key() != "qlae_folder":
            return True
        footprint = self._kept_footprint()
        if footprint is None:
            return False
        geometry, source_crs = footprint
        bounds = geometry.boundingBox()
        return self._fit_preview_to_dem_extent(
            (
                bounds.xMinimum(), bounds.yMinimum(),
                bounds.xMaximum(), bounds.yMaximum(),
            ),
            source_crs,
        )

    def _fit_preview_to_dem_extent(self, extent_values, source_crs):
        """Fit a DEM footprint in its CRS to the preview paper."""

        if _bbox84(source_crs, extent_values) is None:
            return False
        extent = QgsRectangle(*extent_values)
        destination_crs = self.previewCanvas.mapSettings().destinationCrs()
        if (
            destination_crs.isValid()
            and source_crs.isValid()
            and source_crs != destination_crs
        ):
            try:
                extent = QgsCoordinateTransform(
                    source_crs,
                    destination_crs,
                    QgsProject.instance().transformContext(),
                ).transformBoundingBox(extent)
            except QgsCsException:
                return False
        if extent.isEmpty():
            return True
        self._sync_paper_magnification()
        self._set_preview_extent(extent)
        self.previewCanvas.setCenter(extent.center())
        self._stablePreviewExtent = QgsRectangle(self.previewCanvas.extent())
        self.previewCanvas.refresh()
        return True

    # -- DEM without a position: converted with a chosen coordinate system ---
    #
    # A CAD drawing or a raster without a position is read, converted and
    # compared with a network DEM in its own window (ConversionDialog: the
    # coordinate system, how to read the coordinates, the CAD layers, then
    # the progress with a Stop button). The converted DEM (qlae_edit_dem/)
    # becomes the local DEM and the result is shown in the Status box.

    def _start_conversion(self, path):
        if self._terrainWorker is not None:
            self.resultEdit.setPlainText(
                tr(
                    "Wait until the analysis has finished.",
                    "解析が終わるまでお待ちください。",
                )
            )
            return
        project_directory = QgsProject.instance().absolutePath()
        if not project_directory:
            self.resultEdit.setPlainText(
                tr(
                    ('A converted DEM is saved beside the QGIS project. '
                     'Save the project first.'),
                    "変換したDEMはQGISプロジェクトの横に保存します。"
                    "先にQGISプロジェクトを保存してください。",
                )
            )
            return
        crs = QgsProject.instance().crs()
        if not crs.isValid():
            crs = self.previewCanvas.mapSettings().destinationCrs()
        target = local_convert.edit_path(
            project_directory, packages.ROOT_FOLDER, path
        )
        dialog = ConversionDialog(path, crs, target, self)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            result = dialog.conversionResult()
        finally:
            dialog.deleteLater()
        if self._localDemPath and not os.path.isfile(self._localDemPath):
            # The same file converted again and stopped: its earlier DEM is
            # gone.
            self._set_local_dem("", None)
        if not accepted or result is None:
            self.resultEdit.setPlainText(
                tr(
                    "Conversion cancelled. The local DEM was not changed.",
                    "変換を取り消しました。ローカルDEMは変えていません。",
                )
            )
            return
        self._show_converted(result["path"], result["record"])

    def _show_converted(self, target, record):
        """Use the converted DEM and show what came of it in the Status box."""

        info, reason = _inspect_local_dem(target)
        if info is None:
            self.resultEdit.setPlainText(
                tr(
                    "The converted DEM cannot be used: {}",
                    "変換したDEMを使えません：{}",
                ).format(reason)
            )
            return
        self._set_local_dem(target, info)
        # From the project folder's name on: the rest of the path is the
        # user's own and long.
        project_directory = QgsProject.instance().absolutePath()
        shown = os.path.relpath(target, os.path.dirname(project_directory))
        text = tr("Converted to a DEM: {}", "DEMに変換しました：{}").format(
            shown
        )
        if not self._fit_preview_to_local_dem():
            # Coordinates read in a coordinate system that does not hold
            # them (mm read as metres, another system): no place to show.
            text += "\n\n" + _off_earth_text()
        parts = [text]
        if (record.get("comparison") or {}).get("skipped") != "no_place":
            # Off the earth the text above says it all; else the comparison.
            parts.extend(_conversion_texts(record))
        parts.append(
            tr(
                ('* This file is temporary. It is put into the ZIP when '
                 'an analysis is run.'),
                "※このファイルは一時ファイルです。解析実行後はZIPに同梱します。",
            )
        )
        self.resultEdit.setPlainText("\n\n".join(parts))

    def _dem_source_available(self):
        index = self.demSourceCombo.currentIndex()
        item = self.demSourceCombo.model().item(index) if index >= 0 else None
        if item is None or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
            return False
        if self._dem_source_key() == "qlae_folder":
            return bool(self._kept_source_key())
        return True

    # The QLAE folder: the DEM tiles kept in the chosen folder.

    def _kept_source_key(self):
        """The source whose kept tiles are used ("" when none)."""
        if self._dem_source_key() != "qlae_folder":
            return ""
        return self.keptSourceCombo.currentData(Qt.ItemDataRole.UserRole) or ""

    def _effective_source_key(self):
        """The source the DEM comes from: for the QLAE folder, the chosen
        kept source (its region, cell size and facts)."""
        key = self._dem_source_key() or ""
        return self._kept_source_key() if key == "qlae_folder" else key

    def _refresh_kept_sources(self, *args):
        """List the sources the chosen folder holds tiles of, with counts,
        keeping the choice when it is still there."""
        del args
        wanted = self._kept_source_key() or getattr(
            self, "_keptSourceWanted", ""
        )
        labels = {
            key: tr(*label)
            for _group, _region, items in dem_sources.GROUPS
            for key, label in items
        }
        self.keptSourceCombo.blockSignals(True)
        try:
            self.keptSourceCombo.clear()
            for key, count in kept_tiles.kept_sources(
                dem_store.chosen_folder()
            ):
                self.keptSourceCombo.addItem(
                    tr("{} ({} tiles)", "{}（{}枚）").format(
                        labels.get(key, key), count
                    ),
                    key,
                )
            index = self.keptSourceCombo.findData(wanted) if wanted else -1
            self.keptSourceCombo.setCurrentIndex(
                max(index, 0) if self.keptSourceCombo.count() else -1
            )
        finally:
            self.keptSourceCombo.blockSignals(False)
        self._keptFootprint = {}

    def _kept_source_changed(self, *args):
        del args
        self._keptSourceWanted = self._kept_source_key()
        self._update_local_dem_footprint()
        self._update_region_label()
        self._update_regional_enabled()
        self._update_run_button()
        # Optional (Advanced settings): the kept area shows as a mesh.
        if dem_store.fit_preview_on_choice():
            self._fit_preview_to_kept_dem()
        self._show_kept_source_status()

    def _show_kept_source_status(self):
        """Explain how the selected kept tiles are used for an area."""

        if self._dem_source_key() != "qlae_folder":
            return
        key = self._kept_source_key()
        if not key:
            self.resultEdit.setPlainText(
                tr(
                    "No stored DEM tiles are available in the QLAE "
                    "folder. Choose a storage folder in Advanced settings "
                    "or acquire DEM data first.",
                    "QLAEフォルダに保存済みのDEMタイルがありません。詳細設定で"
                    "保存場所を選ぶか、先にDEMデータを取得してください。",
                )
            )
            return
        label = self.keptSourceCombo.currentText()
        if key.startswith("gsi:"):
            detail = tr(
                "Stored elevation PNG tiles are read together for the "
                "analysis area. Select the area; individual PNG files do "
                "not need to be chosen.",
                "保存済みの標高PNGタイルを、解析範囲に合わせてまとめて読み込み"
                "ます。PNGを個別に選ぶ必要はありません。",
            )
        else:
            detail = tr(
                "Stored DEM tiles are read together for the analysis area.",
                "保存済みのDEMタイルを、解析範囲に合わせてまとめて読み込み"
                "ます。",
            )
        self.resultEdit.setPlainText(
            tr("QLAE folder: {}", "QLAEフォルダ：{}").format(label)
            + "\n" + detail + "\n"
            + tr(
                "No data outside the outlined coverage; no new tiles "
                "are downloaded.",
                "表示された網目の外にデータはありません。新たなタイルの"
                "ダウンロードは行いません。",
            )
        )

    def _kept_footprint(self):
        ('(geometry, crs) the kept tiles of the chosen source cover, or '
         'None.')
        key = self._kept_source_key()
        if not key:
            return None
        cache = getattr(self, "_keptFootprint", None)
        if cache is None:
            cache = self._keptFootprint = {}
        if key not in cache:
            # Tiles not worked out yet count as boxes meanwhile; they are
            # worked out in the background and the mesh drawn again.
            pending = []
            wkt = kept_tiles.footprint_wkt(
                dem_store.chosen_folder(), key, pending
            )
            if pending:
                self._coverageView.start_held(key, pending)
            cache[key] = (
                QgsGeometry.fromWkt(wkt) if wkt else None,
                QgsCoordinateReferenceSystem(
                    "EPSG:{}".format(kept_tiles.footprint_epsg(key))
                ),
            )
        geometry, crs = cache[key]
        return (
            (geometry, crs)
            if geometry is not None and not geometry.isNull()
            else None
        )

    def _confirm_gifu_terms(self):
        """Consent is required by the Gifu elevation map before use."""
        if getattr(self, "_gifuTermsAccepted", False):
            return True
        terms = sources.get("gifu_grid")["facts"]["terms"]
        while True:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle(tr("Gifu data use", "岐阜県データの利用"))
            box.setText(tr(
                "Please review and accept Gifu Prefecture's data terms "
                "before downloading.",
                "取得前に岐阜県のデータ利用条件を確認し、同意してください。",
            ))
            box.setInformativeText(tr(
                "Attribution and non-commercial use are required; some uses "
                "also need survey-law approval.",
                "出典表示と非営利利用が条件です。用途によって測量法上の承認も必要です。",
            ))
            box.setDetailedText(terms)
            open_button = box.addButton(
                tr("Open terms", "利用条件を開く"),
                QMessageBox.ButtonRole.ActionRole,
            )
            agree_button = box.addButton(
                tr("I agree", "同意して続行"),
                QMessageBox.ButtonRole.AcceptRole,
            )
            box.addButton(QMessageBox.StandardButton.Cancel)
            # Each paragraph on one line, as in the other notices.
            _keep_message_lines(box)
            box.exec()
            if box.clickedButton() == open_button:
                QDesktopServices.openUrl(QUrl(terms))
                continue
            if box.clickedButton() == agree_button:
                self._gifuTermsAccepted = True
                return True
            return False

    def _run_analysis(self):
        if self._maps4qgisPending is not None:
            self._show_status(
                tr(
                    ('Wait until Maps4QGIS finishes preparing the '
                     'analysis ZIP.'),
                    "Maps4QGISが解析ZIPを準備し終わるまでお待ちください。",
                )
            )
            return
        if self._terrainWorker is not None:
            # While running, the Run button is the Stop button.
            self._terrainWorker.cancel()
            self.runButton.setEnabled(False)
            self.resultEdit.setPlainText(
                tr("Stopping analysis...", "解析を中止しています…")
            )
            return
        try:
            specification = self._terrain_specification()
        except ValueError as error:
            self.resultEdit.setPlainText(str(error))
            return

        package_path = specification["package_path"]
        # Analyses are never overwritten: their ZIP can be open in QGIS
        # (exported layers), and Windows cannot replace an open file.
        if os.path.exists(package_path):
            self.resultEdit.setPlainText(_name_taken_text())
            self._update_run_button()
            return
        self._overwritePackagePath = None
        specification["overwrite"] = False
        if (
            _bbox84(
                QgsCoordinateReferenceSystem.fromWkt(
                    specification["aoi_crs_wkt"]
                ),
                specification["aoi_bbox"],
            )
            is None
        ):
            self.resultEdit.setPlainText(
                tr(
                    'The analysis area is not a place on the earth in '
                    "the preview's "
                    'coordinate system. Bring the preview back to the '
                    'map (QGIS main '
                    'map button). For a converted DEM, check its '
                    'coordinate system '
                    "and plane unit and convert it again.",
                    "解析範囲が、プレビューの座標系で地球上の位置になっていません。"
                    "プレビューを地図のある場所に戻してください（QGISメイン地図から取得"
                    "するボタン）。変換したDEMなら、座標系と平面の単位を確かめて、"
                    "もう一度変換してください。",
                )
            )
            return
        if (specification.get("source_key") == "gifu_grid"
                and not self._confirm_gifu_terms()):
            return
        if not self._confirm_dem_size(specification):
            return

        if "watershed" in specification.get("outputs", ()):
            # The user should know the analysis covers more than they chose.
            self.resultEdit.setPlainText(_watershed_status_text())
        else:
            self.resultEdit.setPlainText(
                tr("Starting analysis...", "解析を開始します…")
            )
        if specification.get("regional_option"):
            # The first regional analysis takes longer (a large download).
            note = self._regional_first_note()
            if note:
                self.resultEdit.append(note)
        self.runButton.setText(tr("Stop", "中止"))
        self._style_run_button(running=True)
        # Enter must not stop a running analysis.
        self.runButton.setDefault(False)
        self.runButton.setAutoDefault(False)
        self.languageButton.setEnabled(False)
        self.loadAnalysisButton.setEnabled(False)
        worker = TerrainJobWorker(specification, self)
        self._terrainWorker = worker
        worker.message.connect(self._show_terrain_message)
        worker.done.connect(self._terrain_finished)
        worker.needs_memory.connect(self.memoryMeter.set_need)
        worker.short_of_memory.connect(self._ask_memory)
        worker.finished.connect(worker.deleteLater)
        self.memoryMeter.start(self._memoryNeed)
        worker.start()
        # The area is in the specification now; drop the selection made for
        # it in the preview (it is also the selection of the project layer).
        aoi_layer = self.aoiLayerCombo.currentLayer()
        if aoi_layer is not None and aoi_layer.selectedFeatureCount() > 0:
            aoi_layer.removeSelection()

    def _confirm_dem_size(self, specification):
        """Before an analysis: ask when the DEM to read is large.

        The size is the DEM held in memory (the cells of the area that is
        fetched, as float64), which is known before anything is downloaded.
        The download itself is not: tile ZIPs differ about tenfold by survey
        year (VIRTUAL SHIZUOKA), and older years are fetched to fill gaps, so
        the notice says it can be larger. Returns whether to go on.
        """

        self._memoryNeed = None
        estimate = _dem_size_estimate(specification)
        if estimate is None:
            return True
        area_km2, cells = estimate
        outputs = specification.get("outputs", ())
        frame_cells = (
            cells / (WATERSHED_WIDEN**2) if "watershed" in outputs else cells
        )
        # Memory QGIS takes on top of what it uses now (also the meter's line).
        need = memory.analysis_need(outputs, cells, frame_cells)
        self._memoryNeed = need
        short, available = memory.too_much(need)
        # The thresholds are areas of a 0.5 m DEM, compared as cell counts.
        reference_cells = 1_000_000.0 / (DEM_NOTICE_REFERENCE_CELL_M**2)
        if available is None:
            # Memory cannot be read here: by the size of the DEM alone.
            strong = cells >= DEM_STRONG_NOTICE_KM2 * reference_cells
        else:
            strong = short
        if not strong and cells < DEM_NOTICE_KM2 * reference_cells:
            return True
        size_gb = cells * DEM_BYTES_PER_CELL / 1e9

        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(
            QMessageBox.Icon.Critical if strong else QMessageBox.Icon.Warning
        )
        box.setWindowTitle(
            tr("Not enough memory", "メモリ不足")
            if short
            else tr("Large DEM", "大きなDEM")
        )
        box.setText(
            tr(
                "The DEM to read is about {} GB (area about {} km²).",
                "読み込むDEMは約{} GBです（範囲 約{} km²）。",
            ).format(_format_gb(size_gb), "{:,.0f}".format(area_km2))
        )
        lines = []
        if available is not None:
            lines.append(
                tr(
                    'The analysis is expected to take about {} GB more '
                    'memory at its peak; '
                    "about {} GB is free now.",
                    "この解析では、一番多いときでメモリを約{} GB多く使う見込みです。"
                    "いま空いているメモリは約{} GBです。",
                ).format(_format_gb(need / 1e9), _format_gb(available / 1e9))
            )
        if short:
            lines.append(_memory_risk_text())
        elif strong:
            lines.append(
                tr(
                    ('Memory may run short and QGIS or the PC may become '
                     'unstable.'),
                    "メモリが足りなくなり、QGISやPCが不安定になるおそれがあります。",
                )
            )
        if "watershed" in specification.get("outputs", ()):
            lines.append(
                tr(
                    ('For catchments, the area is read {:g} times wider '
                     'and higher.'),
                    "流域範囲図のため、範囲を縦横{:g}倍に広げて読み込みます。",
                ).format(WATERSHED_WIDEN)
            )
        if specification.get("source_kind") != "local":
            lines.append(
                tr(
                    ('Depending on the location, the download can be '
                     'larger than this.'),
                    "ダウンロードする箇所によっては、サイズがこれより大きくなる場合があります。",
                )
            )
        lines.append(
            tr(
                "Making the area smaller is recommended. Continue?",
                "範囲を狭くすることをおすすめします。続けますか？",
            )
            if strong
            else tr(
                "The analysis takes time. Continue?",
                "解析に時間がかかります。続けますか？",
            )
        )
        box.setInformativeText("\n".join(lines))
        box.setStandardButtons(
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(
            QMessageBox.StandardButton.Cancel
            if strong
            else QMessageBox.StandardButton.Ok
        )
        _keep_message_lines(box)
        return box.exec() == QMessageBox.StandardButton.Ok

    def _ask_memory(self, need, available):
        ('Before the heaviest step (the analysis waits): free memory is '
         'short.')
        worker = self._terrainWorker
        if worker is None:
            return
        box = QMessageBox(self)
        use_plugin_font(box)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(tr("Not enough memory", "メモリ不足"))
        box.setText(
            tr(
                'The analysis is paused: its next step needs about {} GB '
                'more memory, '
                "and about {} GB is free now.",
                "解析を一時停止しています。次の処理でメモリを約{} GB多く使う見込みですが、"
                "いま空いているメモリは約{} GBです。",
            ).format(_format_gb(need / 1e9), _format_gb(available / 1e9))
        )
        box.setInformativeText(
            _memory_risk_text()
            + "\n"
            + tr(
                "Closing other programs frees memory. Stop the analysis?",
                "ほかのアプリを閉じるとメモリが空きます。解析を中止しますか？",
            )
        )
        stop = box.addButton(
            tr("Stop", "中止"), QMessageBox.ButtonRole.RejectRole
        )
        box.addButton(
            tr("Continue", "続行"), QMessageBox.ButtonRole.AcceptRole
        )
        box.setDefaultButton(stop)
        _keep_message_lines(box)
        box.exec()
        worker.answer_memory(box.clickedButton() is not stop)

    def _terrain_specification(self):
        project_directory = QgsProject.instance().absolutePath()
        if not project_directory:
            raise ValueError(
                tr(
                    "Save the QGIS project before running an analysis.",
                    "解析を実行する前にQGISプロジェクトを保存してください。",
                )
            )
        analysis_name = self.analysisNameEdit.text().strip()
        if not analysis_name:
            # Blank name: use the local run time. The field stays blank so the
            # next run gets its own name instead of overwriting this one.
            analysis_name = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        area_wkt, area_parts, area_box, crs, area_mode, area_clip = (
            self._analysis_area()
        )
        outputs = []
        if self.hillshadeCheck.isChecked():
            outputs.append("hillshade")
        if self.slopeCheck.isChecked():
            outputs.append("slope")
        if self.csMapCheck.isChecked():
            outputs.append("cs_map")
        if self.contoursCheck.isChecked():
            outputs.append("contours")
        if self.watershedCheck.isEnabled() and self.watershedCheck.isChecked():
            outputs.append("watershed")
        option = self._regionalOption
        regional_option = (
            option["key"]
            if option is not None
            and self.regionalCheck.isEnabled()
            and self.regionalCheck.isChecked()
            else None
        )
        if not outputs:
            raise ValueError(
                tr(
                    "Choose at least one analysis output.",
                    "解析出力を1つ以上選択してください。",
                )
            )

        source_key = self._dem_source_key() or dem_sources.DEFAULT_KEY
        # The QLAE folder: the kept source's own key, read offline.
        offline_store = source_key == "qlae_folder"
        if offline_store:
            source_key = self._kept_source_key()
            if not source_key:
                raise ValueError(self.demSourceNote.text())
        source_kind = source_key.partition(":")[0]
        if not offline_store and not self._dem_source_available():
            raise ValueError(
                self.demSourceNote.text()
                or tr(
                    "This DEM source cannot be used here.",
                    "この取得元はここでは使えません。",
                )
            )
        source_path = ""
        source_name = ""
        if source_kind == "local":
            source_path = self._localDemPath
            if not source_path:
                raise ValueError(
                    tr(
                        "Choose a local DEM file.",
                        "ローカルDEMファイルを選んでください。",
                    )
                )
            if not os.path.isfile(source_path):
                raise ValueError(
                    tr(
                        "The local DEM file was not found: {}",
                        "ローカルDEMファイルが見つかりません：{}",
                    ).format(source_path)
                )
            source_name = os.path.basename(source_path)

        return {
            "analysis_name": analysis_name,
            "package_path": packages.package_path(
                project_directory, analysis_name
            ),
            "plugin_version": _plugin_version(),
            "source_key": source_key,
            "source_kind": source_kind,
            "offline_store": offline_store,
            # The country's regional analysis chosen (terrain/sources/:
            # OPTION), done by its own route; None when not chosen.
            "regional_option": regional_option,
            "source_path": source_path,
            "source_name": source_name,
            "outputs": outputs,
            "area_mode": area_mode,
            "preview_landscape": self._previewLandscape,
            # The view the user saw when running, including the surroundings.
            # Analysis management shows exactly this view again.
            "preview_view": self._current_preview_view(),
            # The DEM for the GeoPDF gets heights in every cell from GSI data
            # (terrain/dem_gaps.py) when the preview is in Japan. Told here:
            # the world map is read in this thread.
            "geopdf_dem_japan": self._preview_in_japan(),
            # Polygons: no WKT yet; the job combines the parts first.
            "aoi_wkt": area_wkt,
            "aoi_parts_wkb": area_parts,
            "aoi_clip": [
                area_clip.xMinimum(),
                area_clip.yMinimum(),
                area_clip.xMaximum(),
                area_clip.yMaximum(),
            ]
            if area_clip is not None
            else None,
            "aoi_bbox": [
                area_box.xMinimum(),
                area_box.yMinimum(),
                area_box.xMaximum(),
                area_box.yMaximum(),
            ],
            "aoi_crs_wkt": gdal_wkt(crs),
            # Folder chosen to keep fetched DEM tiles ("": this QGIS run only).
            "dem_store_dir": dem_store.chosen_folder(),
        }

    def _current_preview_view(self):
        extent = self.previewCanvas.extent()
        crs = self.previewCanvas.mapSettings().destinationCrs()
        if extent.isEmpty() or not crs.isValid():
            return None
        return {
            "extent": [
                extent.xMinimum(),
                extent.yMinimum(),
                extent.xMaximum(),
                extent.yMaximum(),
            ],
            "crs_wkt": gdal_wkt(crs),
            "orientation": "landscape"
            if self._previewLandscape
            else "portrait",
        }

    def _analysis_area(self):
        """(area WKT, polygon parts, bounding box, CRS, mode, clip)
        of the analysis.

        Map-extent area: the WKT of the view; no parts. Polygon area: no WKT
        but the polygons as WKB, combined in the analysis job (worker thread):
        combining many polygons (a forest plan of 146,920) took long in the
        UI thread and could fail on a broken polygon. The bounding box serves
        the DEM size notice before that. Clip: with "selected only" off, the
        preview rectangle the combined polygons are cut to (else None).
        """
        if self.mapExtentAreaRadio.isChecked():
            # Analyse exactly what the preview shows. The stored stable extent
            # is only the rectangle kept across resizes; after a portrait /
            # landscape switch the visible extent is wider or taller than it.
            # Fall back to it only while a resize is still being settled.
            settling = (
                self._resizePreviewExtent is not None
                or self._previewFrozenForWindowChange
            )
            if settling and self._stablePreviewExtent is not None:
                extent = QgsRectangle(self._stablePreviewExtent)
            else:
                extent = self.previewCanvas.extent()
            crs = self.previewCanvas.mapSettings().destinationCrs()
            if extent.isEmpty() or not crs.isValid():
                raise ValueError(
                    tr(
                        "The preview extent is not ready.",
                        "プレビュー範囲を取得できません。",
                    )
                )
            return (
                QgsGeometry.fromRect(extent).asWkt(12),
                None,
                QgsRectangle(extent),
                crs,
                "map_extent",
                None,
            )

        layer = self.aoiLayerCombo.currentLayer()
        if layer is None:
            raise ValueError(
                tr(
                    "Choose a polygon layer.",
                    "ポリゴンレイヤーを選択してください。",
                )
            )
        if self.selectedOnlyCheck.isChecked():
            if layer.selectedFeatureCount() == 0:
                raise ValueError(
                    tr(
                        ('Select at least one polygon, or turn off '
                         'selected features only.'),
                        "1つ以上のポリゴンを選択するか、「選択地物のみ」を解除してください。",
                    )
                )
            features = layer.getSelectedFeatures(
                QgsFeatureRequest().setNoAttributes()
            )
            clip = None
        else:
            # Not the whole layer: the polygons in the preview (the paper),
            # cut to it, as outlined there. A layer can cover a region far
            # wider than the paper (a forest plan of a whole district).
            clip = self._preview_rect_in(layer.crs())
            if clip is None:
                raise ValueError(
                    tr(
                        "The preview extent is not ready.",
                        "プレビュー範囲を取得できません。",
                    )
                )
            features = layer.getFeatures(
                QgsFeatureRequest().setNoAttributes().setFilterRect(clip)
            )
        parts = []
        box = None
        for feature in features:
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            parts.append(bytes(geometry.asWkb()))
            if box is None:
                box = QgsRectangle(geometry.boundingBox())
            else:
                box.combineExtentWith(geometry.boundingBox())
        if not parts or box is None:
            raise ValueError(
                tr(
                    "The area has no usable geometry.",
                    "範囲に使用可能な形状がありません。",
                )
            )
        if clip is not None:
            box = box.intersect(clip)
            if box.isEmpty():
                raise ValueError(
                    tr(
                        "The area has no usable geometry.",
                        "範囲に使用可能な形状がありません。",
                    )
                )
        return None, parts, box, layer.crs(), "polygon", clip

    def _preview_rect_in(self, crs):
        """The preview extent as a rectangle in crs, or None."""

        extent = self.previewCanvas.extent()
        preview_crs = self.previewCanvas.mapSettings().destinationCrs()
        if extent.isEmpty():
            return None
        if crs.isValid() and preview_crs.isValid() and crs != preview_crs:
            try:
                extent = QgsCoordinateTransform(
                    preview_crs, crs, QgsProject.instance().transformContext()
                ).transformBoundingBox(extent)
            except QgsCsException:
                return None
        return None if extent.isEmpty() else QgsRectangle(extent)

    def _show_terrain_message(self, message):
        # A second line comes from work running beside the steps.
        if is_japanese():
            message = "\n".join(
                _japanese_terrain_message(line) for line in message.split("\n")
            )
        self.resultEdit.setPlainText(message)

    def _terrain_finished(self, result, cancelled, error):
        # The worker is deleted once its thread has ended (finished, see
        # _run_analysis): it still runs a moment after telling it is done
        # (releasing a large DEM can take a while), and Qt stops QGIS when a
        # running thread is destroyed.
        self._terrainWorker = None
        self.memoryMeter.stop()
        # The fetch may have brought a coverage mesh up to date.
        self._coverageView.forget()
        self._refresh_dem_source_availability()
        self._update_coverage_mesh()
        self.runButton.setText(tr("Run", "実行"))
        self._style_run_button(running=False)
        self.runButton.setDefault(True)
        self._update_run_button()
        self.languageButton.setEnabled(True)
        self.loadAnalysisButton.setEnabled(True)
        if cancelled:
            self.resultEdit.setPlainText(
                tr("Analysis cancelled.", "解析を中止しました。")
            )
            self._restore_overwritten_package()
            return
        if error:
            self.resultEdit.setPlainText(
                tr("Analysis stopped: {}", "解析を中止しました：{}").format(
                    _terrain_error_text(error)
                )
            )
            self._refresh_saved_analyses()
            self._restore_overwritten_package()
            return

        package_path = result["package_path"]
        manifest = result["manifest"]
        self._refresh_saved_analyses(package_path)
        self._add_package_layers(package_path, manifest)
        self._overwritePackagePath = None
        fallback = (
            _coverage_gap_text(manifest)
            + _grass_fallback_text(manifest)
            + _tile_reuse_text(manifest)
            + _geopdf_dem_missing_text(manifest)
            + _regional_text(manifest)
        )
        removed = result.get("edited_dem_removed")
        if removed:
            # The placed DEM now lives in the analysis ZIP only.
            if self._localDemPath and packages.is_same_file_path(
                removed, self._localDemPath
            ):
                self._set_local_dem("", None)
            fallback += "\n" + tr(
                ('The placed DEM was put into the analysis ZIP and '
                 'removed from its folder.'),
                "位置合わせしたDEMは解析のZIPに入れ、専用フォルダからは消しました。",
            )
        if self._enter_management(package_path):
            # The switch cleared the status; the details are in the summary.
            self.resultEdit.setPlainText(
                tr("Analysis saved: {}", "解析を保存しました：{}").format(
                    manifest["analysis_name"]
                )
                + fallback
            )
        else:
            self.resultEdit.setPlainText(
                tr("Analysis saved.", "解析を保存しました。")
                + fallback
                + "\n"
                + _analysis_summary(manifest, package_path)
            )
        self._bring_to_front()

    def _restore_overwritten_package(self):
        path = self._overwritePackagePath
        self._overwritePackagePath = None
        if not path or not os.path.isfile(path):
            return
        try:
            self._add_package_layers(path, packages.read_manifest(path))
        except packages.PackageError:
            pass

    def _refresh_saved_analyses(self, selected_path=None):
        current = selected_path or self.savedAnalysisCombo.currentData()
        self.savedAnalysisCombo.blockSignals(True)
        self.savedAnalysisCombo.clear()
        for name, path, manifest in packages.list_packages(
            QgsProject.instance().absolutePath()
        ):
            self.savedAnalysisCombo.addItem(name, path)
            self.savedAnalysisCombo.setItemData(
                self.savedAnalysisCombo.count() - 1,
                manifest,
                Qt.ItemDataRole.UserRole + 1,
            )
        index = self.savedAnalysisCombo.findData(current)
        if index >= 0:
            self.savedAnalysisCombo.setCurrentIndex(index)
        self.savedAnalysisCombo.blockSignals(False)
        self.loadAnalysisButton.setEnabled(self.savedAnalysisCombo.count() > 0)
        # The saved analyses decide which names are taken.
        self._update_run_button()

    def _open_analysis_folder(self):
        project_directory = QgsProject.instance().absolutePath()
        if not project_directory:
            self.resultEdit.setPlainText(
                tr(
                    ('Save the QGIS project first. Analyses are stored '
                     'next to it.'),
                    "先にQGISプロジェクトを保存してください。解析はその隣に保存されます。",
                )
            )
            return
        folder = packages.storage_directory(project_directory)
        if not os.path.isdir(folder):
            # Do not create folders in the project directory just for viewing.
            self.resultEdit.setPlainText(
                tr(
                    "No analysis has been saved for this project yet.\n{}",
                    "このプロジェクトにはまだ解析が保存されていません。\n{}",
                ).format(folder)
            )
            return
        path = self.savedAnalysisCombo.currentData()
        if path and os.path.isfile(path) and _show_file_in_file_manager(path):
            return
        # Nothing chosen, or the file manager could not select it.
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _load_selected_analysis(self):
        path = self.savedAnalysisCombo.currentData()
        if not path:
            return
        try:
            manifest = packages.read_manifest(path)
        except packages.PackageError:
            self.resultEdit.setPlainText(
                tr(
                    "The analysis results could not be loaded.",
                    "解析結果を読み込めません。",
                )
            )
            return
        # Loading switches to analysis management; the analysis name field and
        # the status box on the input page are left untouched.
        source = manifest.get("source", {})
        self._set_dem_source(
            dem_sources.key_from_legacy(
                source.get("kind", "local"), source.get("requested_dataset")
            )
        )
        output_keys = manifest.get("outputs", {})
        self.hillshadeCheck.setChecked("hillshade" in output_keys)
        self.slopeCheck.setChecked("slope" in output_keys)
        self.csMapCheck.setChecked("cs_map" in output_keys)
        self.contoursCheck.setChecked("contours" in output_keys)
        self.watershedCheck.blockSignals(True)
        self.watershedCheck.setChecked("watershed" in output_keys)
        self.watershedCheck.blockSignals(False)
        self._add_package_layers(path, manifest)
        if self._enter_management(path):
            # Shown after the switch cleared the status. The analysis name
            # field on the input page is deliberately not filled in.
            self.resultEdit.setPlainText(
                tr("Loaded analysis: {}", "解析を読み込みました：{}").format(
                    manifest["analysis_name"]
                )
            )
        else:
            # Stayed on the input page, so say why there.
            self.resultEdit.setPlainText(
                tr(
                    "The analysis results could not be loaded.",
                    "解析結果を読み込めません。",
                )
            )

    def _remove_package_layers(self, package_path):
        absolute = os.path.abspath(package_path)
        project = QgsProject.instance()
        remove_ids = [
            layer.id()
            for layer in project.mapLayers().values()
            if layer.customProperty("qlae/package_path", "") == absolute
            and _is_session_analysis_layer(layer)
        ]
        if remove_ids:
            project.removeMapLayers(remove_ids)

    def _clear_session_analysis_layers(self):
        # The managed analysis layers are about to go; return to the inputs
        # so the window reopens in its normal state.
        self._exit_management()
        self._remove_session_layers()

    def _remove_session_layers(self, keep_package_path=None):
        """Remove session analysis layers from the main map.

        Layers made permanent (planned Layers export) are never touched.
        ``keep_package_path`` keeps the layers of the analysis in use.
        """

        keep = (
            os.path.abspath(keep_package_path) if keep_package_path else None
        )
        project = QgsProject.instance()
        remove_ids = [
            layer.id()
            for layer in project.mapLayers().values()
            if _is_session_analysis_layer(layer)
            and (
                keep is None
                or layer.customProperty("qlae/package_path", "") != keep
            )
        ]
        if remove_ids:
            # Stop a render that may still be drawing these layers; otherwise
            # its finished image can be shown after removal as a ghost.
            self.mainCanvas.stopRendering()
            project.removeMapLayers(remove_ids)
        _prune_empty_output_groups(project.layerTreeRoot())
        if remove_ids:
            _repaint_canvas_without_cache(self.mainCanvas)
            # Repeat once the removal and deleteLater() calls have been
            # processed. The canvas outlives this dialog (plugin unload).
            canvas = self.mainCanvas
            QTimer.singleShot(0, lambda: _repaint_canvas_without_cache(canvas))

    def _add_package_layers(self, package_path, manifest):
        # The main map holds only the analysis in use: drop earlier analyses
        # (their ZIPs remain and can be loaded again) and this package's own
        # older copy before adding it.
        self._remove_session_layers(keep_package_path=package_path)
        self._remove_package_layers(package_path)
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        plugin_group = _top_level_output_group(root)
        analysis_name = manifest["analysis_name"]
        existing = plugin_group.findGroup(analysis_name)
        if existing is not None:
            plugin_group.removeChildNode(existing)
        analysis_group = plugin_group.insertGroup(0, analysis_name)
        terrain_group = analysis_group.addGroup(tr("Terrain", "地形"))
        outputs = manifest.get("outputs", {})

        def add(member_key, name, group, visible=True, style=None):
            member = outputs.get(member_key)
            if not member:
                return None
            layer = QgsRasterLayer(
                packages.vsi_path(package_path, member), name
            )
            if not layer.isValid():
                return None
            layer.setCustomProperty(
                "qlae/package_path", os.path.abspath(package_path)
            )
            layer.setCustomProperty("qlae/session_managed", True)
            layer.setCustomProperty(OUTPUT_KEY_PROPERTY, member_key)
            if style is not None:
                style(layer)
            project.addMapLayer(layer, False)
            node = group.addLayer(layer)
            node.setItemVisibilityChecked(visible)
            # Keep the legend (symbology) collapsed in the layer panel.
            node.setExpanded(False)
            return layer

        # Top to bottom. Slope is a terrain derivative (only its colours come
        # from the original MORIZON), so it belongs here, not under a risk
        # group.
        # Hillshade is multiplied, so its position barely matters; the opaque
        # DEM goes last where it does not cover the others.
        def add_vector(member_key, style_key, name, visible=True):
            member = outputs.get(member_key)
            if not member:
                return
            layer = QgsVectorLayer(
                packages.vsi_path(package_path, member), name, "ogr"
            )
            if not layer.isValid():
                return
            style = outputs.get(style_key)
            if style:
                _load_packaged_style(layer, package_path, style)
            # After the style: loading a QML replaces the custom properties.
            layer.setCustomProperty(
                "qlae/package_path", os.path.abspath(package_path)
            )
            layer.setCustomProperty("qlae/session_managed", True)
            layer.setCustomProperty(OUTPUT_KEY_PROPERTY, member_key)
            project.addMapLayer(layer, False)
            node = terrain_group.addLayer(layer)
            node.setItemVisibilityChecked(visible)
            node.setExpanded(False)

        # Lines above the rasters: catchments, then contours.
        add_vector(
            "watershed", "watershed_style", tr("Catchments", "流域範囲")
        )
        # Contours come out hidden (shown when wanted).
        add_vector(
            "contours", "contours_style", tr("Contours", "等高線"), False
        )
        add(
            "slope",
            tr("Slope", "傾斜"),
            terrain_group,
            True,
            _style_morizon_slope,
        )
        add(
            "hillshade",
            tr("Hillshade", "陰影起伏"),
            terrain_group,
            True,
            _style_hillshade,
        )
        add("cs_map", tr("CS Map", "CS立体図"), terrain_group, True)
        # The DEM is input data, not a result: its own group below.
        data_group = analysis_group.addGroup(tr("Data", "データ"))
        dem_layer = add("dem", tr("DEM", "DEM"), data_group, False)
        if dem_layer is not None:
            # Its credit, with the survey years where known, in the layer's
            # metadata (shown in its properties).
            _set_layer_rights(
                dem_layer, _dem_credit_with_years(manifest.get("source") or {})
            )
        # Open: it can also hold the regional orthophotos.
        data_group.setExpanded(True)
        self._add_regional_layers(
            package_path, manifest, analysis_group, data_group
        )
        analysis_group.setExpanded(True)
        self.previewCanvas.refresh()

    def _add_regional_layers(
        self, package_path, manifest, analysis_group, data_group
    ):
        """The regional analysis's layers (its route listed them in the
        manifest): its maps in a group of their own, "Regional analysis", at
        the top of the analysis (it carries the regional mark: analysis
        management lists it in its right-hand column); the layers there for
        the base map (an orthophoto) in the basic Data group above the DEM,
        not drawn."""
        regional = manifest.get("regional") or {}
        layers = regional.get("layers") or []
        if not layers:
            return
        project = QgsProject.instance()
        group = None
        reference = None
        for item in layers:
            source = packages.vsi_path(package_path, item["member"])
            if item.get("kind") == "vector":
                layer = QgsVectorLayer(
                    source
                    + (
                        "|layername=" + item["layer"]
                        if item.get("layer")
                        else ""
                    ),
                    tr(*item["name"]),
                    "ogr",
                )
            else:
                layer = QgsRasterLayer(source, tr(*item["name"]))
            if not layer.isValid():
                continue
            if item.get("style"):
                _load_packaged_style(layer, package_path, item["style"])
            # After the style: loading a QML replaces the custom properties.
            layer.setCustomProperty(
                "qlae/package_path", os.path.abspath(package_path)
            )
            layer.setCustomProperty("qlae/session_managed", True)
            if item.get("excludes"):
                # A basic layer it is shown instead of (analysis management
                # ticks only one of the two).
                layer.setCustomProperty(EXCLUDES_PROPERTY, item["excludes"])
            if item.get("legend"):
                layer.setCustomProperty(LEGEND_PDF_PROPERTY, item["legend"])
            if item.get("credit"):
                # Its credit, for a print layout with it on the map, and in
                # the layer's metadata (with the year of the data).
                layer.setCustomProperty(
                    LAYER_CREDIT_PROPERTY, json.dumps(list(item["credit"]))
                )
                _set_layer_rights(layer, tr(*item["credit"]))
            project.addMapLayer(layer, False)
            if item.get("role") in ("base_map", "data"):
                # Data (the DSM), or an orthophoto (drawn in the preview
                # under the other ticked layers, like a base map): in the
                # Data group above the DEM.
                layer.setCustomProperty(REGIONAL_DATA_PROPERTY, True)
                if item["role"] == "base_map":
                    layer.setCustomProperty(ORTHOPHOTO_PROPERTY, True)
                node = data_group.insertLayer(0, layer)
                node.setItemVisibilityChecked(False)
            elif item.get("role") == "reference":
                # Published data shown as it is (not an analysis): a group
                # of its own above the regional analysis.
                if reference is None:
                    reference = analysis_group.insertGroup(
                        0, tr("Published data", "公開データ")
                    )
                    reference.setCustomProperty(
                        REGIONAL_GROUP_PROPERTY, "reference"
                    )
                node = reference.addLayer(layer)
                node.setItemVisibilityChecked(False)
            else:
                if group is None:
                    group = analysis_group.insertGroup(
                        1 if reference is not None else 0,
                        tr("Regional analysis", "地域の解析"),
                    )
                    group.setCustomProperty(REGIONAL_GROUP_PROPERTY, True)
                node = group.addLayer(layer)
                # Always off at first (in the layer panel, so in analysis
                # management too), whatever the route recorded.
                node.setItemVisibilityChecked(False)
            node.setExpanded(False)

    def _bring_to_front(self):
        """Return attention to the analysis window when a result is ready.

        The window is deliberately not always-on-top: users can place it behind
        QGIS while working on the map. Analysis completion brings it back once.
        """
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _switch_language(self):
        set_language(ENGLISH if is_japanese() else JAPANESE)
        self.languageChanged.emit()

    def _normal_geometry_for_saving(self):
        if self.isMaximized() or self.isMinimized() or self.isFullScreen():
            # Qt's normalGeometry() can be screen-sized; prefer our record.
            return self._lastNormalGeometry or self.normalGeometry()
        if (
            self._fills_available_screen()
            and self._lastNormalGeometry is not None
        ):
            return self._lastNormalGeometry
        return self.geometry()

    def save_window_geometry(self):
        """Remember the window position and size for the next opening."""

        geometry = self._normal_geometry_for_saving()
        if geometry.width() <= 0 or geometry.height() <= 0:
            return
        settings = QgsSettings()
        settings.setValue(
            WINDOW_GEOMETRY_KEY,
            [geometry.x(), geometry.y(), geometry.width(), geometry.height()],
        )
        settings.setValue(WINDOW_MAXIMIZED_KEY, self.isMaximized())

    def restore_saved_window_geometry(self):
        """Put the window where it was last time. Run before the first show().

        Return False when nothing usable is saved (then the caller centres it).
        """

        settings = QgsSettings()
        try:
            x, y, width, height = (
                int(value) for value in settings.value(WINDOW_GEOMETRY_KEY, [])
            )
        except (TypeError, ValueError):
            return False
        if width <= 0 or height <= 0:
            return False
        # The screen it was on may be gone (a monitor removed).
        screen = QApplication.screenAt(QRect(x, y, width, height).center())
        if screen is None:
            return False
        available = screen.availableGeometry()
        width = min(width, available.width())
        height = min(height, available.height())
        # Keep the whole window, including the title bar, on that screen.
        x = max(available.left(), min(x, available.right() - width + 1))
        y = max(available.top(), min(y, available.bottom() - height + 1))
        self._aSeriesLayoutTimer.stop()
        self.setGeometry(x, y, width, height)
        self._set_hidden_child_geometry()
        self._apply_a_series_layout()
        if settings.value(WINDOW_MAXIMIZED_KEY, False, type=bool):
            self.setWindowState(
                self.windowState() | Qt.WindowState.WindowMaximized
            )
        return True

    def take_state(self):
        normal_geometry = self._normal_geometry_for_saving()
        state = {
            "normal_geometry": (
                normal_geometry.x(),
                normal_geometry.y(),
                normal_geometry.width(),
                normal_geometry.height(),
            ),
            "was_maximized": self.isMaximized(),
            "was_minimized": self.isMinimized(),
            "dem_source": self._dem_source_key(),
            "kept_source": self._kept_source_key()
            or getattr(self, "_keptSourceWanted", ""),
            "regional_option_checked": self.regionalCheck.isChecked(),
            "analysis_name": self.analysisNameEdit.text(),
            "saved_analysis_path": self.savedAnalysisCombo.currentData(),
            "outputs": {
                "hillshade": self.hillshadeCheck.isChecked(),
                "slope": self.slopeCheck.isChecked(),
                "cs_map": self.csMapCheck.isChecked(),
                "contours": self.contoursCheck.isChecked(),
                "watershed": self.watershedCheck.isChecked(),
            },
            "aoi_layer_id": _layer_id(self.aoiLayerCombo.currentLayer()),
            "local_dem_path": self._localDemPath,
            "overlay_layer_id": _layer_id(
                self.overlayLayerCombo.currentLayer()
            ),
            "base_map_layer_id": _layer_id(self.baseMapCombo.currentLayer()),
            "area_mode": (
                "map_extent"
                if self.mapExtentAreaRadio.isChecked()
                else "polygon"
            ),
            "selected_only": self.selectedOnlyCheck.isChecked(),
            "preview_landscape": self._previewLandscape,
            "result_text": self.resultEdit.toPlainText(),
        }
        if self._in_management() and self._explorePreviewView:
            # Save the explore view; the management view is rebuilt from the
            # analysis itself after the new window is shown.
            state.update(self._explorePreviewView)
            state["management"] = {
                "path": self._managementPackagePath,
                "checked_ids": self.managementPanel.checkedLayerIds(),
            }
        else:
            state.update(self._preview_view_state())
        return state

    def restore_state(self, state):
        # This runs while the replacement language window is still hidden.
        # Keep all top-level geometry changes before its first show().
        dem_source = state.get("dem_source")
        if dem_source and ":" not in dem_source:
            # State saved before the grouped source list.
            dem_source = dem_sources.key_from_legacy(
                dem_source, state.get("gsi_dataset")
            )
        self._keptSourceWanted = state.get("kept_source") or ""
        self.regionalCheck.setChecked(
            bool(state.get("regional_option_checked", True))
        )
        self._set_dem_source(dem_source)
        self.analysisNameEdit.setText(state.get("analysis_name", ""))
        outputs = state.get("outputs", {})
        self.hillshadeCheck.setChecked(outputs.get("hillshade", True))
        self.slopeCheck.setChecked(outputs.get("slope", True))
        self.csMapCheck.setChecked(outputs.get("cs_map", True))
        self.contoursCheck.setChecked(outputs.get("contours", True))
        self.watershedCheck.blockSignals(True)
        self.watershedCheck.setChecked(outputs.get("watershed", False))
        self.watershedCheck.blockSignals(False)
        self.selectedOnlyCheck.setChecked(state.get("selected_only", True))
        # The preview extent unless a polygon layer was chosen (both set:
        # unchecking one radio of the group does not check the other).
        polygon = state.get("area_mode", "map_extent") == "polygon"
        self.polygonAreaRadio.setChecked(polygon)
        self.mapExtentAreaRadio.setChecked(not polygon)

        project = QgsProject.instance()
        aoi = project.mapLayer(state.get("aoi_layer_id", ""))
        overlay = project.mapLayer(state.get("overlay_layer_id", ""))
        base_map = project.mapLayer(state.get("base_map_layer_id", ""))
        if aoi is not None:
            self.aoiLayerCombo.setLayer(aoi)
        local_dem = state.get("local_dem_path", "")
        if local_dem and os.path.isfile(local_dem):
            info, _reason = _inspect_local_dem(local_dem)
            if info is not None:
                self._set_local_dem(local_dem, info)
        self._refresh_saved_analyses(state.get("saved_analysis_path"))
        self._refresh_preview_layer_choices()
        if overlay is not None:
            self.overlayLayerCombo.setLayer(overlay)
        if base_map is not None:
            self.baseMapCombo.setLayer(base_map)
        self._set_preview_orientation(
            state.get("preview_landscape", False), adjust_window=False
        )
        self._aSeriesLayoutTimer.stop()
        normal_geometry = state.get("normal_geometry")
        if normal_geometry and len(normal_geometry) == 4:
            self.setGeometry(*normal_geometry)
        self._set_hidden_child_geometry()
        self._apply_a_series_layout()
        if state.get("was_maximized"):
            self.setWindowState(
                self.windowState() | Qt.WindowState.WindowMaximized
            )
        elif state.get("was_minimized"):
            self.setWindowState(
                self.windowState() | Qt.WindowState.WindowMinimized
            )
        self.resultEdit.setPlainText(state.get("result_text", ""))
        self._pendingInspectionRefresh = False
        if state.get("preview_extent") or (
            state.get("preview_center") and state.get("preview_scale", 0) > 0
        ):
            # Keep resize events from capturing the canvas's temporary default
            # view before the rebuilt window has completed its first layout.
            self._previewInitialized = False
            self._pendingPreviewView = dict(state)
        self._pendingManagement = state.get("management")
        self._rebuiltForLanguage = True

    def cleanup(self, clear_analysis_layers=False):
        if clear_analysis_layers:
            self._clear_session_analysis_layers()
        self._coverageView.cleanup()
        worker = self._terrainWorker
        if worker is not None:
            self._terrainWorker = None
            # This window is going: the worker no longer reports to it.
            for signal in (
                worker.message,
                worker.done,
                worker.needs_memory,
                worker.short_of_memory,
            ):
                try:
                    signal.disconnect()
                except (TypeError, RuntimeError):
                    pass
            worker.cancel()
            if not worker.wait(5000):
                # Still in a step that cannot stop at once (a large CS Map,
                # say): keep it apart from the window until its thread ends
                # (it is deleted then, see _run_analysis). Destroying a
                # running thread with the window would stop QGIS.
                worker.setParent(None)
                _RUNNING_WORKERS.add(worker)
                worker.finished.connect(
                    lambda w=worker: _RUNNING_WORKERS.discard(w)
                )
            self.memoryMeter.stop()
        self._aSeriesLayoutTimer.stop()
        self._windowInteractionTimer.stop()
        self._windowStateTimer.stop()
        self._previewResizeTimer.stop()
        if self._previewFrozenForWindowChange:
            self.previewCanvas.freeze(False)
            self._previewFrozenForWindowChange = False
        if self._previewAoiLayer is not None:
            try:
                self._previewAoiLayer.selectionChanged.disconnect(
                    self._refresh_preview_polygon
                )
            except (TypeError, RuntimeError):
                pass
            self._previewAoiLayer = None
        for signal, slot in (
            (self.mainCanvas.destinationCrsChanged, self._queue_main_crs_sync),
            (QgsProject.instance().layersAdded, self._queue_layer_choices),
            (QgsProject.instance().layersRemoved, self._queue_layer_choices),
            (
                QgsProject.instance().layerTreeRoot().layerOrderChanged,
                self._queue_layer_choices,
            ),
            (
                QgsProject.instance().readProject,
                self._project_was_read,
            ),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self.previewRubber.reset(Qgis.GeometryType.Polygon)
        self.localDemRubber.reset(Qgis.GeometryType.Polygon)
        self.regionRubber.reset(Qgis.GeometryType.Line)
        self.previewCanvas.setLayers([])
        for source_id in list(self._tileCopyWatches):
            self._unwatch_tile_source(source_id)
        for _zoom, copy in self._previewTileCopies.values():
            copy.deleteLater()
        self._previewTileCopies = {}
        for _key, finder in self._tileZoomFinders.values():
            finder.cancel()
        self._tileZoomFinders = {}
        # Put the project layers' scale limits back and stop following the
        # layer panel.
        self._scaleSuspender.restore()
        try:
            QgsProject.instance().layerTreeRoot().visibilityChanged.disconnect(
                self._queue_preview_layers
            )
        except (TypeError, RuntimeError):
            pass
        try:
            QApplication.instance().focusWindowChanged.disconnect(
                self._focus_window_changed
            )
        except (TypeError, RuntimeError):
            pass
        self._previewLayersTimer.stop()
        self._layerChoicesTimer.stop()
        for button, _in_use in self._visibility_buttons():
            button.detach()


def _layer_id(layer):
    return layer.id() if layer is not None else ""


def _show_file_in_file_manager(path):
    ('Open the file manager with ``path`` selected. Return False if not '
     'possible.')
    path = os.path.abspath(path)
    if sys.platform.startswith("win"):
        # "/select," and the path must be separate arguments for explorer.
        return QProcess.startDetached(
            "explorer.exe", ["/select,", QDir.toNativeSeparators(path)]
        )
    if sys.platform == "darwin":
        return QProcess.startDetached("open", ["-R", path])
    # Linux and others: the freedesktop FileManager1 D-Bus interface
    # (Nemo, Nautilus, Dolphin, Caja, ...).
    uri = QUrl.fromLocalFile(path).toString(
        QUrl.ComponentFormattingOption.FullyEncoded
    )
    process = QProcess()
    process.start(
        "dbus-send",
        [
            "--session",
            "--print-reply",
            "--dest=org.freedesktop.FileManager1",
            "--type=method_call",
            "/org/freedesktop/FileManager1",
            "org.freedesktop.FileManager1.ShowItems",
            "array:string:{}".format(uri),
            "string:",
        ],
    )
    if not process.waitForStarted(2000):
        return False
    if not process.waitForFinished(5000):
        # The file manager may still be starting; do not open a second window.
        return True
    return (
        process.exitStatus() == QProcess.ExitStatus.NormalExit
        and process.exitCode() == 0
    )


_DEM_LABEL_ROLE = Qt.ItemDataRole.UserRole + 2


def _inspect_local_dem(path, max_side=1024):
    """Check a file can be a DEM and find the area that holds values.

    Returns (info, None) or (None, reason). No raster is marked as
    "elevation", so this only rejects what cannot be one: unreadable files,
    no georeferencing, more than one band, and 8-bit integers (256 levels:
    shaded relief, classes or display images). The valid area is found on a
    reduced copy (at most ``max_side`` pixels a side), so it is quick even
    for large DEMs and accurate to about one reduced pixel.
    """
    import numpy as np
    from osgeo import gdal

    try:
        dataset = gdal.Open(path)
    except RuntimeError:
        dataset = None
    if dataset is None:
        return None, tr("GDAL cannot open it.", "GDALで開けません。")
    if dataset.RasterCount != 1:
        return None, tr(
            "It has {} bands; a DEM has one.",
            "{}バンドあります。DEMは1バンドです。",
        ).format(dataset.RasterCount)
    band = dataset.GetRasterBand(1)
    if band.DataType in (gdal.GDT_Byte, getattr(gdal, "GDT_Int8", -1)):
        return None, tr(
            "It is an 8-bit raster (256 levels), not an elevation raster.",
            "8ビット（256段階）のラスタで、標高のラスタではありません。",
        )
    gt = dataset.GetGeoTransform(can_return_null=True)
    crs_wkt = dataset.GetProjection()
    if gt is None or not crs_wkt:
        return None, tr(
            "It has no coordinate reference system or position.",
            "座標系または位置の情報がありません。",
        )
    cols, rows = dataset.RasterXSize, dataset.RasterYSize
    factor = max(1.0, max(cols, rows) / float(max_side))
    out_cols = max(1, int(round(cols / factor)))
    out_rows = max(1, int(round(rows / factor)))
    data = band.ReadAsArray(buf_xsize=out_cols, buf_ysize=out_rows)
    if data is None:
        return None, tr("Its values cannot be read.", "値を読めません。")
    data = data.astype("float64")
    valid = np.isfinite(data) & (np.abs(data) < 1e30)
    nodata = band.GetNoDataValue()
    if nodata is not None:
        valid &= data != nodata
    if not valid.any():
        return None, tr("It holds no values.", "値が入っていません。")
    valid_rows = np.where(valid.any(axis=1))[0]
    valid_cols = np.where(valid.any(axis=0))[0]
    # Reduced pixel edges back to full-resolution pixel positions.
    c0 = valid_cols[0] * cols / out_cols
    c1 = (valid_cols[-1] + 1) * cols / out_cols
    r0 = valid_rows[0] * rows / out_rows
    r1 = (valid_rows[-1] + 1) * rows / out_rows
    corners = [
        gdal.ApplyGeoTransform(gt, c, r) for c in (c0, c1) for r in (r0, r1)
    ]
    xs = [point[0] for point in corners]
    ys = [point[1] for point in corners]
    dataset = None
    return {
        "crs_wkt": crs_wkt,
        "valid_extent": (min(xs), min(ys), max(xs), max(ys)),
        "footprint_wkt": _valid_footprint_wkt(
            valid, gt, cols / out_cols, rows / out_rows, crs_wkt
        ),
    }, None


def _valid_footprint_wkt(valid, gt, scale_x, scale_y, crs_wkt):
    """Outline of the cells holding values, from the reduced mask."""
    from osgeo import gdal, ogr, osr

    rows, cols = valid.shape
    reduced_gt = (
        gt[0],
        gt[1] * scale_x,
        gt[2] * scale_y,
        gt[3],
        gt[4] * scale_x,
        gt[5] * scale_y,
    )
    raster = gdal.GetDriverByName("MEM").Create(
        "", cols, rows, 1, gdal.GDT_Byte
    )
    raster.SetGeoTransform(reduced_gt)
    raster.SetProjection(crs_wkt)
    band = raster.GetRasterBand(1)
    band.WriteArray(valid.astype("uint8"))
    reference = osr.SpatialReference()
    reference.ImportFromWkt(crs_wkt)
    memory = ogr.GetDriverByName("Memory").CreateDataSource("")
    layer = memory.CreateLayer("valid", reference, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("value", ogr.OFTInteger))
    # The band is its own mask, so only cells with values become polygons.
    gdal.Polygonize(band, band, layer, 0)
    collection = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in layer:
        geometry = feature.GetGeometryRef()
        if geometry is not None:
            collection.AddGeometry(geometry.Clone())
    if collection.IsEmpty():
        return ""
    merged = collection.UnionCascaded()
    # Stair steps of the reduced cells are smoothed a little.
    merged = merged.SimplifyPreserveTopology(abs(reduced_gt[1]) * 0.5)
    return merged.ExportToWkt()


# Within this distance (pixels) of the preview centre the snap marker jumps
# to the centre and the wheel zooms about it.
PREVIEW_CENTRE_SNAP_PX = 15
# The red cross shows only within this distance of the centre.
PREVIEW_CENTRE_CROSS_PX = 45
# The preview zooms out at most until the whole earth fills its width: the
# earth as tile maps draw it, the Web Mercator world (EPSG:3857), put into
# the preview's CRS.
WEB_MERCATOR_WORLD = (
    -20037508.3428,
    -20037508.3428,
    20037508.3428,
    20037508.3428,
)
# Smallest width of the right panel (with the plugin's text size, ui_fonts).
CONTROL_PANEL_MIN_WIDTH = 600
# Below this agreement the converted DEM is taken as not lying where the
# network DEM has the same land.
CONVERT_LOW_AGREEMENT = 0.8


def _off_earth_text(converted=True):
    """Why a (converted) DEM has no place, and what to check."""

    # The finding first, as its own paragraph; then what was done and what
    # to check.
    if not converted:
        return tr(
            "This DEM's coordinates are not a place on the earth in its "
            'coordinate '
            "system.\n\n"
            "So the preview was not moved.\n"
            "Its coordinate system or units may be wrong.",
            "このDEMの座標は、その座標系では地球上の位置になりません。\n\n"
            "そのためプレビューは動かしていません。\n"
            "座標系か単位が違っている可能性があります。",
        )
    return tr(
        "The converted DEM's coordinates are not a place on the earth in "
        'the chosen '
        "coordinate system.\n\n"
        "So the preview was not moved.\n"
        'Check the coordinate system and the plane unit (a drawing in mm '
        'read as '
        "metres lands far outside), then convert the file again.",
        "変換したDEMの座標が、選んだ座標系では地球上の位置になりません。\n\n"
        "そのためプレビューは動かしていません。\n"
        "座標系と平面の単位を確かめて（mm単位の図面をmとして読むと、はるか遠くになります）、"
        "もう一度変換してください。",
    )


def _conversion_reference_text(kind, dataset):
    """The network DEM a converted DEM was compared with, for the user."""

    if not kind:
        return ""
    name = (
        tr("GSI elevation tiles", "国土地理院 標高タイル")
        if kind == "gsi"
        else "AWS Terrarium"
    )
    return "{} ({})".format(name, dataset) if dataset else name


def _conversion_texts(record):
    """(summary, details) of a converted DEM from its record, for the Status
    box: the summary (two lines), then what it was compared with, the
    agreement, the height ratio and datum difference, and the notes.
    """

    comparison = record.get("comparison") or {}
    crs = record.get("crs", "")
    fit = comparison.get("fit")
    reference = _conversion_reference_text(
        comparison.get("reference"), comparison.get("dataset")
    )
    lines = [
        tr("File: {}", "元のファイル：{}").format(
            record.get("original_file", "")
        ),
        tr("Coordinate system: {}", "座標系：{}").format(crs),
    ]
    reading = [tr("unit {}", "単位 {}").format(record.get("unit") or "m")]
    if record.get("swapped_xy"):
        reading.insert(0, tr("X and Y swapped", "XとYを入れ替え"))
    lines.append(
        tr("Read as: {}", "読み方：{}").format(tr(", ", "、").join(reading))
    )
    if reference:
        lines.append(
            tr("Compared with: {}", "比べた相手：{}").format(reference)
        )
    check_list = tr(
        "When the agreement is low, check:\n"
        "  - the coordinate system (the wrong zone)\n"
        "  - a drawing in local (site) coordinates\n"
        "  - a plane unit other than metres (mm, ...)\n"
        "  - X and Y swapped (survey X north, Y east kept as they are)\n"
        "  - a drawing in the old Tokyo datum (off by a few hundred metres)",
        "一致率が低いときは、次を確かめてください：\n"
        "  ・座標系（系）の選び間違い\n"
        "  ・任意座標（現場の座標）で描かれた図面\n"
        "  ・平面の単位がmでない（mmなど）\n"
        "  ・XとYの入れ替え（測量のX＝北、Y＝東のまま）\n"
        "  ・旧日本測地系の図面（数百mずれます）",
    )
    notes = []
    if fit:
        lines += [
            tr(
                "Agreement r = {:.2f} ({:,} cells compared)",
                "一致率 r = {:.2f}（{:,}セルで比較）",
            ).format(fit["r"], fit["n"]),
            tr("Height ratio a = {:.3g}", "高さの比 a = {:.3g}").format(
                fit["a"]
            ),
            tr(
                ('Height datum difference b = {:+.1f} m (this DEM minus '
                 'the network DEM)'),
                "基準の差 b = {:+.1f} m（このDEM − ネットワークDEM）",
            ).format(fit["b"]),
        ]
        summary = tr(
            "Converted DEM ({}): agreement r = {:.2f}",
            "変換DEM（{}）：一致率 r = {:.2f}",
        ).format(crs, fit["r"])
        if fit["r"] < CONVERT_LOW_AGREEMENT:
            summary += "\n" + tr(
                "Low: check the coordinate system and units.",
                "低い一致率です。座標系と単位を確かめてください。",
            )
            notes.append(check_list)
        elif not 0.9 <= fit["a"] <= 1.1:
            summary += "\n" + tr(
                "The height unit may not be metres (ratio {:.3g}).",
                "高さの単位がmでない可能性があります（比 {:.3g}）。",
            ).format(fit["a"])
            notes.append(
                tr(
                    'Heights change {:.3g} times as much as the network '
                    "DEM's: the "
                    "height unit may not be metres.",
                    "高さの変化がネットワークDEMの{:.3g}倍です。高さの単位がmでない"
                    "可能性があります。",
                ).format(fit["a"])
            )
        else:
            summary += "\n" + tr(
                "Height ratio {:.2f}, datum difference {:+.1f} m.",
                "高さの比 {:.2f}、基準の差 {:+.1f} m。",
            ).format(fit["a"], fit["b"])
            notes.append(
                tr(
                    "It agrees well with the network DEM.",
                    "ネットワークDEMとよく一致しています。",
                )
            )
            if abs(fit["b"]) >= 1.0:
                notes.append(
                    tr(
                        'The datum difference changes only the contour '
                        'values; '
                        'hillshade, slope, CS Map and catchments are not '
                        'affected.',
                        "基準の差は等高線の数値にだけ表れます。陰影・傾斜・CS立体図・"
                        "流域範囲には影響しません。",
                    )
                )
    else:
        skipped = comparison.get("skipped")
        if comparison.get("error"):
            reason = tr(
                "The network DEM could not be fetched: {}",
                "ネットワークDEMを取得できませんでした：{}",
            ).format(comparison["error"])
        elif skipped == "no_place":
            reason = tr(
                ('In this coordinate system the coordinates are not a '
                 'place on the earth.'),
                "この座標系では、座標が地球上の位置になりません。",
            )
        elif skipped == "too_wide":
            reason = tr(
                "It covers too wide an area to compare.",
                "範囲が広すぎて比べていません。",
            )
        else:
            reason = tr(
                'Too few cells overlap the network DEM to compare: '
                'outside its '
                "area, or placed somewhere else.",
                "ネットワークDEMと重なる値が少なく、比べられませんでした（提供範囲の外か、"
                "別の場所に置かれています）。",
            )
        summary = (
            tr(
                "Converted DEM ({}): not compared.",
                "変換DEM（{}）：比べられませんでした。",
            ).format(crs)
            + "\n"
            + tr(
                "Check the coordinate system and units.",
                "座標系と単位を確かめてください。",
            )
        )
        lines.append(reason)
        notes.append(check_list)
    details = (
        "\n".join(lines)
        + "\n\n"
        + tr("Notes:", "注意事項：")
        + "\n"
        + "\n".join(notes)
    )
    return summary, details


# ISO 216 A sizes, (short side, long side) in mm.
PAPER_SIZES_MM = {
    "A5": (148, 210),
    "A4": (210, 297),
    "A3": (297, 420),
    "A2": (420, 594),
    "A1": (594, 841),
    "A0": (841, 1189),
}
DEFAULT_PAPER = "A4"
# The paper scales offered beside the preview. Other scales come from the
# main map (at start or with its button) or from a change of paper size,
# and are shown as they are.
PREVIEW_SCALES = (500, 1000, 2500, 5000, 10000, 20000, 25000, 50000, 100000)
EXPORT_DPI_CHOICES = (96, 150, 200, 300, 600)
# Range for a resolution typed in with "Custom...": QGIS's own (map export
# dialog and layout export resolution).
CUSTOM_DPI_RANGE = (1, 3000)
# The processing limit (resolution) is rounded down to these steps.
LIMIT_DPI_STEP = 50
DEFAULT_EXPORT_DPI = 200
# The GeoPDF starts at the default export resolution of a QGIS print layout.
DEFAULT_GEOPDF_DPI = 300
# Above this many pixels per image the export asks first, offering the
# processing limit of the paper (at 300 dpi: A1 is about 70 million, A2 35
# million).
LARGE_EXPORT_PIXELS = 60_000_000
# Field map app (PWA) that opens the GeoPDF export; the overview page links
# on to the app itself (https://avid.mokuren.ne.jp/fieldmap/).
AVID_MAPS_URL = "https://avid.mokuren.ne.jp/avidmaps/system_overview.php"
# The manual beside the plugin's files (the button at the right of the
# language button).
MANUAL_FILE = "manual_quick_landscape_analysis_explorer.html"


def _style_without_custom_properties():
    """Style categories for the exported .qml files: all but custom properties
    (the plugin's markers live there)."""

    category = getattr(QgsMapLayer, "StyleCategory", QgsMapLayer)
    all_styles = category.AllStyleCategories
    custom = category.CustomProperties
    flags_type = getattr(QgsMapLayer, "StyleCategories", None)
    if isinstance(flags_type, type):  # QGIS 3 (PyQt5): QFlags
        return flags_type(all_styles) & ~flags_type(custom)
    # QGIS 4 (PyQt6): the operators give an int; turn it back into the type.
    return category(int(all_styles) & ~int(custom))


# The one print layout the plugin keeps (each analysis replaces it).
TERRARIUM_NOTICE_HIDDEN_KEY = "qlae/terrarium_notice_hidden"
WMS_EXPORT_NOTICE_HIDDEN_KEY = "qlae/wms_export_notice_hidden"
FIELD_CRS_NOTICE_HIDDEN_KEY = "qlae/field_crs_notice_hidden"
# Mercator CRSs also told by their code (projectionAcronym() is "merc").
MERCATOR_AUTHIDS = ("EPSG:3857", "EPSG:3395", "EPSG:900913", "EPSG:3785")
WINDOW_GEOMETRY_KEY = "qlae/window_geometry"
WINDOW_MAXIMIZED_KEY = "qlae/window_maximized"

PRINT_LAYOUT_NAME = "Quick Landscape Analysis Explorer"
# Regional layers the print layout knows by their files (also once exported,
# without the plugin's properties).
VALLEY_FLOW_FILE = "valley_flow.tif"
CS_VALLEY_FILES = ("cs_valley_high.tif", "cs_valley_low.tif")
# The narrowest (mm) the area summary is placed, and the width the legend
# leaves it beside itself (its longest line unwrapped).
SUMMARY_MIN_W = 55.0
SUMMARY_ROOM_W = 68.0
# The narrowest (mm) the note on the CS Valley under the legend is wrapped.
VALLEY_NOTE_MIN_W = 42.0
# A regional layer's credit ([en, ja] as JSON): a print layout lists it when
# the layer is on its map.
LAYER_CREDIT_PROPERTY = "qlae/credit"
# The member of the analysis ZIP holding a legend PDF of the layer's default
# style (terrain/legend_pdf.py), written beside a GeoPDF that shows it.
LEGEND_PDF_PROPERTY = "qlae/legend_pdf"

# Image export: (file dialog filter, extension, QgsMapRendererTask format).
IMAGE_FORMATS = (
    # (name on the button, file dialog filter, extension, QgsMapRendererTask
    # format)
    ("PNG", "PNG (*.png)", ".png", "PNG"),
    ("JPG", "JPEG (*.jpg *.jpeg)", ".jpg", "JPG"),
    ("TIF", "TIFF (*.tif *.tiff)", ".tif", "TIF"),
)
# Extensions a typed file name may already end with, for each format.
_IMAGE_EXTENSIONS = {
    "PNG": (".png",),
    "JPG": (".jpg", ".jpeg"),
    "TIF": (".tif", ".tiff"),
}
IMAGE_FORMAT_KEY = "qlae/image_format"
# The page sizes of the print layout, in the order of its switch button
# (names of PAPER_SIZES_MM; the first is the default).
LAYOUT_PAPERS = ("A4", "A3")
LAYOUT_PAPER_KEY = "qlae/print_layout_paper"
# The analysis checks as last chosen (+ the output key, or "regional").
ANALYSIS_CHECK_KEY = "qlae/analysis_check/"


def stored_layout_paper():
    """The print layout's page size chosen last time."""

    name = QgsSettings().value(LAYOUT_PAPER_KEY, LAYOUT_PAPERS[0], type=str)
    return name if name in LAYOUT_PAPERS else LAYOUT_PAPERS[0]


def _stored_image_format():
    """The image format chosen last time (PNG at first)."""

    name = QgsSettings().value(IMAGE_FORMAT_KEY, "PNG", type=str)
    return name if name in _IMAGE_EXTENSIONS else "PNG"


# One exported image (4 bytes per pixel) over about 2 GB gets a stronger
# notice; it can still be exported as it is. Not a limit of Qt: a 2.3 GB
# QImage was made under Qt 5.15 (QGIS 3.44), 2026-11-13.
VERY_LARGE_IMAGE_BYTES = 2**31 - 1


def _write_image_crs(path, crs_wkt):
    """Record the CRS next to the image (.aux.xml); the world file has none."""

    if not crs_wkt:
        return
    try:
        from osgeo import gdal

        dataset = gdal.Open(path)
        if dataset is not None:
            dataset.SetProjection(crs_wkt)
            dataset = None
    except Exception:  # noqa: BLE001 - the image itself is already saved
        return


def _timestamp_note_text():
    return tr(
        "Leave blank to use a timestamp.", "解析時空白はタイムスタンプで命名"
    )


def _name_taken_short_text():
    return tr("This name already exists", "同じ名称が存在します")


def _name_taken_text():
    return tr(
        "An analysis with this name already exists. Change the analysis name.",
        "同じ名称が存在します。解析名を変えてください。",
    )


def make_print_layout(
    parent,
    iface,
    name,
    landscape,
    layers,
    legend_layers,
    extent,
    crs,
    description,
    credits,
    summary,
    base_map=None,
):
    """Ask once, then make the plugin's one print layout and open it.

    Used by the Print layout button and by the layer panel menu of exported
    groups; the page size is the one chosen at the button. Returns the text
    for the status, or None when cancelled.
    """
    paper = stored_layout_paper()
    manager = QgsProject.instance().layoutManager()
    # The plugin keeps one print layout: each analysis replaces the last.
    existing = manager.layoutByName(PRINT_LAYOUT_NAME)
    guide = _print_layout_guide(name, paper)
    question = guide
    if existing is not None:
        previous = existing.customProperty("qlae/analysis_name", "") or "?"
        question += "\n\n" + tr(
            ('The print layout made before ({}) is replaced with this '
             'analysis.'),
            "前に作った印刷レイアウト（{}）を、この解析のものに置き換えます。",
        ).format(previous)
    box = QMessageBox(parent)
    use_plugin_font(box)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(tr("Print layout", "印刷レイアウト"))
    box.setText(question)
    make_button = box.addButton(
        tr("Replace and make", "置き換えて作る")
        if existing is not None
        else tr("Make", "作る"),
        QMessageBox.ButtonRole.AcceptRole,
    )
    # The standard Cancel, as in the plugin's other message boxes.
    cancel_button = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(make_button)
    box.setEscapeButton(cancel_button)
    box.exec()
    if box.clickedButton() is not make_button:
        return None
    try:
        layout = _build_print_layout(
            name,
            landscape,
            layers,
            legend_layers,
            extent,
            crs,
            description,
            credits,
            summary,
            base_map,
            paper,
        )
    except Exception as error:  # noqa: BLE001 - keep the old layout
        return tr(
            "The print layout could not be made: {}",
            "印刷レイアウトを作れませんでした：{}",
        ).format(error)
    layout.setName(PRINT_LAYOUT_NAME)
    layout.setCustomProperty("qlae/analysis_name", name)
    # Replace the old layout only once the new one is ready.
    if existing is not None:
        manager.removeLayout(existing)
    manager.addLayout(layout)
    if iface is not None and hasattr(iface, "openLayoutDesigner"):
        iface.openLayoutDesigner(layout)
    # The same guide, with "made" for "make".
    return (
        tr(
            "Made the {} print layout of “{}” (layout name: {}).",
            "{}の印刷レイアウトを作りました：解析「{}」（レイアウト名：{}）。",
        ).format(paper, name, PRINT_LAYOUT_NAME)
        + "\n"
        + guide.split("\n", 1)[1]
    )


def _print_layout_guide(name, paper):
    """What a print layout of the analysis shows, before it is made."""

    return tr(
        "Make the {} print layout of the analysis “{}”.\n"
        "A print layout draws the layers as they look in the main map.\n"
        'Use it as it is, or change the look with the layer settings in '
        'the main map.',
        "{}の印刷レイアウトを作ります：解析「{}」\n"
        "印刷レイアウトは、メイン画面のレイヤーと同じ見た目で描かれます。\n"
        "このまま使うことも、メイン画面のレイヤーの設定で見た目を変えることもできます。",
    ).format(paper, name)


def _layout_description(manifest):
    """Lines describing the data and methods of an analysis (print layout)."""

    if not manifest:
        return ""
    # The lines list everything the analysis made, shown on the map or not:
    # say so first, so a listed layer missing from the map is not a mismatch.
    lines = [
        tr(
            ('Analysis this document is based on (including layers not '
             'shown on the map)'),
            "この書類の元になった解析（地図に表示していないものを含みます）",
        )
    ]
    created = manifest.get("created_at", "")
    try:
        created = (
            datetime.datetime.fromisoformat(created)
            .astimezone()
            .strftime("%Y-%m-%d")
        )
    except (TypeError, ValueError):
        created = created[:10]
    if created:
        lines.append(tr("Made: {}", "作成日：{}").format(created))
    grid = manifest.get("analysis_grid", {}) or {}
    cell = float(grid.get("cell_size_m", 0.0) or 0.0)
    mode = (manifest.get("area", {}) or {}).get("mode", "")
    area_name = (
        tr("map view", "画面の範囲")
        if mode == "map_extent"
        else tr("polygon layer", "ポリゴンレイヤー")
    )
    if cell and grid.get("columns") and grid.get("rows"):
        lines.append(
            tr(
                "Area: {} (about {:,.0f} m × {:,.0f} m)",
                "範囲：{}（約 {:,.0f} m × {:,.0f} m）",
            ).format(area_name, cell * grid["columns"], cell * grid["rows"])
        )
    source = manifest.get("source", {}) or {}
    dataset = source.get("dataset") or source.get("name", "")
    # Survey years where the source names them per tile (VIRTUAL SHIZUOKA,
    # Rhineland-Palatinate): tiles of one area can be from different years.
    years = [str(year) for year in source.get("survey_years") or ()]
    if dataset and years:
        lines.append(
            tr(
                "DEM: {} (surveyed {}; analysed on a {:.2f} m grid)",
                "DEM：{}（{}年の測量、{:.2f} mのグリッドで解析）",
            ).format(dataset, tr(", ", "・").join(years), cell)
        )
    elif dataset:
        lines.append(
            tr(
                "DEM: {} (analysed on a {:.2f} m grid)",
                "DEM：{}（{:.2f} mのグリッドで解析）",
            ).format(dataset, cell)
        )
    outputs = manifest.get("outputs", {}) or {}
    if "hillshade" in outputs:
        lines.append(tr("Hillshade: from the DEM", "陰影起伏：DEMから作成"))
    if "slope" in outputs:
        lines.append(
            tr(
                "Slope: degrees, classes of 5° from 20° to 45°",
                "傾斜：度。20°から45°まで5°ごとの区分",
            )
        )
    if "cs_map" in outputs:
        lines.append(
            tr(
                "CS Map: curvature and slope combined",
                "CS立体図：曲率と傾斜を重ねたもの",
            )
        )
    contours_info = manifest.get("contours") or {}
    if "contours" in outputs:
        lines.append(
            tr(
                'Contours: every {:g} m (thicker every 20 m and {:g} m), '
                'from a DEM averaged to 5 m '
                "and smoothed",
                "等高線：{:g} m間隔（20 m・{:g} mごとに太線）。DEMを5 mに平均してなめらかにしたもの",
            ).format(
                contours_info.get("interval_m", 10),
                contours_info.get("index_interval_m", 100),
            )
        )
    watershed_info = manifest.get("watershed") or {}
    if "watershed" in outputs:
        # Analyses made before the numpy computation have no engine: GRASS.
        if watershed_info.get("engine", "grass") == "grass":
            text = tr(
                "Catchments: GRASS r.watershed (MFD), smallest {:g} ha",
                "流域範囲：GRASS r.watershed（MFD）、最小{:g} ha",
            )
        else:
            text = tr(
                'Catchments: computed in the plugin (MFD, as GRASS '
                'r.watershed), '
                "smallest {:g} ha",
                "流域範囲：プラグイン内の計算（MFD、GRASS r.watershedに準じる）、最小{:g} ha",
            )
        lines.append(text.format(watershed_info.get("min_area_ha", 5)))
    lines.append(
        "Quick Landscape Analysis Explorer {}".format(
            manifest.get("plugin_version", "")
        ).strip()
    )
    return "\n".join(lines)


def _dem_credit(source):
    """Credit line for the DEM of an analysis."""

    kind = source.get("kind", "")
    if kind == "gsi":
        return tr(
            "GSI elevation tiles ({})", "国土地理院 標高タイル（{}）"
        ).format(source.get("dataset", ""))
    if kind == "local":
        conversion = source.get("conversion") or {}
        if conversion.get("original_file"):
            # A DEM without a position, converted with a chosen coordinate
            # system.
            return tr(
                "Local file: {} (converted)", "ローカルファイル：{}（変換）"
            ).format(conversion["original_file"])
        return tr("Local file: {}", "ローカルファイル：{}").format(
            source.get("name", "")
        )
    if source.get("credit"):
        # The credit line in the form the provider asks for, kept as it is.
        credit = "{} — {}".format(source.get("dataset", ""), source["credit"])
        if is_japanese() and kind in _PROVIDER_COUNTRIES:
            credit = "{}：{}".format(_PROVIDER_COUNTRIES[kind], credit)
        return credit
    provider = source.get("provider", "")
    separator = ", "
    if is_japanese():
        separator = "、"
        if kind in _JAPANESE_PROVIDERS:
            provider = _JAPANESE_PROVIDERS[kind]
        elif kind in _PROVIDER_COUNTRIES and provider:
            # The provider's own wording is the attribution: keep it as it
            # is, with the country in Japanese.
            provider = "{}：{}".format(_PROVIDER_COUNTRIES[kind], provider)
    parts = [provider, source.get("dataset", "")]
    if source.get("licence"):
        parts.append(source["licence"])
    elif source.get("attribution"):
        parts.append(source["attribution"])
    return separator.join(part for part in parts if part)


# DEM providers by name in Japanese display (Japanese sources) ...
_JAPANESE_PROVIDERS = {
    "vs_lp": "静岡県（VIRTUAL SHIZUOKA）",
    "nagano_sabo": "長野県 砂防課",
    "nagano_rinmu": "長野県 林務部",
    "gifu_grid": "岐阜県",
}
# ... and the country put before an overseas provider's own wording.
_PROVIDER_COUNTRIES = {
    "ahn_dtm": "オランダ",
    "ign_mnt": "フランス",
    "linz_dem": "ニュージーランド",
    "rlp_dgm1": "ドイツ",
    "by_dgm1": "ドイツ",
    "terrarium": "全世界",
}


def _set_layer_rights(layer, text):
    """The layer's credit as the rights in its metadata (layer properties)."""
    from qgis.core import QgsLayerMetadata

    if not text:
        return
    metadata = (
        layer.metadata()
        if layer.metadata() is not None
        else QgsLayerMetadata()
    )
    metadata.setRights([text])
    layer.setMetadata(metadata)


def _dem_credit_with_years(source):
    """The DEM's credit line, with its survey years where the source gives
    them (AHN4: 2020-2022)."""
    credit = _dem_credit(source) if source else ""
    years = [str(year) for year in source.get("survey_years") or ()]
    if credit and years:
        credit += tr(" (surveyed {})", "（{}年の測量）").format(
            tr(", ", "・").join(years)
        )
    return credit


def _draws_within(layer, extent, crs):
    """Whether a project layer draws something within ``extent`` (in
    ``crs``): a feature there (vector), or its extent meeting it (a raster
    file). Web layers (tiles, WMS) are taken as drawing: what they hold
    there is not known here."""
    try:
        transform = QgsCoordinateTransform(
            crs, layer.crs(), QgsProject.instance()
        )
        area = transform.transformBoundingBox(extent)
    except Exception:  # noqa: BLE001 - when in doubt, credited
        return True
    if layer.type() == Qgis.LayerType.Vector:
        request = QgsFeatureRequest().setFilterRect(area).setLimit(1)
        request.setNoAttributes()
        return next(iter(layer.getFeatures(request)), None) is not None
    if (
        layer.type() == Qgis.LayerType.Raster
        and layer.providerType() == "gdal"
    ):
        return layer.extent().intersects(area)
    if "cyberjapandata.gsi.go.jp" in layer.source():
        # GSI tiles are Japan's: credited only for a map in Japan (the same
        # world map as the region shown at the top of the window).
        try:
            to84 = QgsCoordinateTransform(
                crs,
                QgsCoordinateReferenceSystem("EPSG:4326"),
                QgsProject.instance(),
            )
            box = to84.transformBoundingBox(extent)
        except Exception:  # noqa: BLE001 - when in doubt, credited
            return True
        near = world_country.touches_country(
            "JP",
            (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()),
        )
        return near is not False
    return True


def _layer_credit(layer):
    ('Credit of a project layer: its metadata rights, or GSI tiles from '
     'the URL.')

    rights = [text for text in layer.metadata().rights() if text.strip()]
    if rights:
        return (
            "{}：{}".format(layer.name(), " / ".join(rights))
            if is_japanese()
            else ("{}: {}".format(layer.name(), " / ".join(rights)))
        )
    if "cyberjapandata.gsi.go.jp" in layer.source():
        return tr(
            "{}: GSI Tiles (Geospatial Information Authority of Japan)",
            "{}：地理院タイル（国土地理院）",
        ).format(layer.name())
    return ""


def _layout_credits(
    manifest,
    layers,
    analysis_layers,
    all_regional=False,
    extent=None,
    crs=None,
):
    """The credits of a print layout: the DEM's, those of the regional
    analysis's layers on the map (``all_regional``: all of them, for a
    record made before the layers are chosen), and those of the project's
    layers on the map that draw something within ``extent`` (in ``crs``)
    there (a Japanese coastline on a Dutch map draws nothing)."""
    lines = []
    source = (manifest or {}).get("source", {}) or {}
    if source:
        lines.append(tr("DEM: {}", "DEM：{}").format(_dem_credit(source)))
    regional = (manifest or {}).get("regional") or {}
    if all_regional:
        credits = [regional.get("credit")] + list(
            regional.get("credits") or []
        )
    else:
        credits = []
        for layer in layers:
            stored = layer.customProperty(LAYER_CREDIT_PROPERTY, "")
            if stored:
                try:
                    credits.append(json.loads(stored))
                except ValueError:
                    pass
    for credit in credits:
        if credit:
            text = tr(*credit) if isinstance(credit, (list, tuple)) else credit
            if text not in lines:
                lines.append(text)
    analysis = set(analysis_layers)
    for layer in layers:
        if layer in analysis or layer.customProperty(
            LAYER_CREDIT_PROPERTY, ""
        ):
            continue
        if (
            extent is not None
            and crs is not None
            and not _draws_within(layer, extent, crs)
        ):
            continue
        credit = _layer_credit(layer)
        if credit and credit not in lines:
            lines.append(credit)
    return "\n".join(lines)


def _summary_for_slope(summary, layer):
    """The summary with the slope classes and mean of the slope layer on the
    map, in that layer's own classes (as unchanged when not worked out)."""
    try:
        from .terrain.area_summary import slope_classes

        function = layer.renderer().shader().rasterShaderFunction()
        items = []
        for item in function.colorRampItemList():
            items.append((float(item.value), item.label, item.color.name()))
        if not items:
            return summary
        if [label for _value, label, _color in items] == [
            item["label"] for item in summary.get("slope_classes") or ()
        ]:
            # The classes the summary already counts (the basic slope): its
            # numbers as they are.
            return summary
        package_path = layer.customProperty("qlae/package_path", "") or None
        manifest = None
        if package_path:
            try:
                manifest = packages.read_manifest(package_path)
            except packages.PackageError:
                manifest = None
        source = layer.source().split("|")[0]
        found = slope_classes(source, items, package_path, manifest)
    except Exception as error:  # noqa: BLE001 - the summary as it was
        _layout_log(
            "Area summary: slope classes of {} not worked out: {}".format(
                layer.name(), error
            )
        )
        return summary
    if not found:
        return summary
    summary = dict(summary)
    summary["slope_classes"], summary["slope_mean"] = found
    return summary


def _safe_area_summary(package_path, manifest):
    ('The area summary for the layout; the layout is made without it on '
     'errors.')

    try:
        from .terrain.area_summary import area_summary

        return area_summary(package_path, manifest)
    except Exception as error:  # noqa: BLE001 - the summary is optional
        QgsMessageLog.logMessage(
            "Area summary skipped: {}".format(error),
            PLUGIN_NAME,
            Qgis.MessageLevel.Warning,
        )
        return None


def _summary_text(summary, show_slope, location=""):
    """Numbers of the area. Slope numbers only when the slope is on the map
    (what is shown and what is summed up stay the same)."""

    lines = [
        tr("Area: {:,.2f} ha", "面積：{:,.2f} ha").format(summary["area_ha"]),
        tr(
            ('Elevation: lowest {:,.0f} m / highest {:,.0f} m / mean '
             '{:,.0f} m (relief {:,.0f} m)'),
            "標高：最低 {:,.0f} m／最高 {:,.0f} m／平均 {:,.0f} m（高低差 {:,.0f} m）",
        ).format(
            summary["elevation_min"],
            summary["elevation_max"],
            summary["elevation_mean"],
            summary["elevation_max"] - summary["elevation_min"],
        ),
    ]
    if show_slope:
        lines.append(
            tr("Mean slope: {:.1f}°", "平均傾斜：{:.1f}°").format(
                summary["slope_mean"]
            )
        )
    if location:
        lines.append(location)
    # Catchments whenever the analysis has them, shown on the map or not.
    if summary.get("catchments") is not None:
        lines.append(
            tr(
                ('Catchments: {} ({} reach the edge of the fetched DEM, '
                 'not whole)'),
                "流域：{}（取得したDEMの端に届き、全体がわからないもの {}）",
            ).format(summary["catchments"], summary.get("catchments_cut") or 0)
        )
        largest = summary.get("largest_catchments") or []
        if largest:
            lines.append(
                tr(
                    "Largest catchments (whole): {}",
                    "大きい流域（流域全体）：{}",
                ).format(
                    " / ".join(
                        "{:,.1f} ha".format(item["area_ha"])
                        for item in largest
                    )
                )
            )
    return "\n".join(lines)


def _location_text(map_item):
    """Centre (latitude, longitude) and the scale on the paper."""

    center = map_item.extent().center()
    try:
        transform = QgsCoordinateTransform(
            map_item.crs(),
            QgsCoordinateReferenceSystem("EPSG:4326"),
            QgsProject.instance(),
        )
        point = transform.transform(center)
    except QgsCsException:
        return tr(
            "Scale on the paper: 1:{:,.0f}", "紙の上の縮尺：1:{:,.0f}"
        ).format(map_item.scale())
    return tr(
        "Centre: {:.5f}° N, {:.5f}° E / scale on the paper 1:{:,.0f}",
        "中心：北緯 {:.5f}°、東経 {:.5f}°／紙の上の縮尺 1:{:,.0f}",
    ).format(point.y(), point.x(), map_item.scale())


# Locator map: an OpenStreetMap layer the plugin makes once in the project.
LOCATOR_URL = ('type=xyz&url=https://tile.openstreetmap.org/{z}/{x}/{y}.pn'
               'g&zmax=19&zmin=0')
LOCATOR_CREDIT = "© OpenStreetMap contributors"
LOCATOR_SCALE = 5.0  # the locator shows this many times the map's width


LOCATOR_SIZE_MM = (72.0, 54.0)
LOCATOR_DPI = 200


def _locator_picture(main_extent, crs):
    """The locator map drawn once into a PNG (base64), or "" when it fails.

    Uses an OpenStreetMap layer that exists only for this drawing: nothing is
    added to the project, and the user's own layers are not touched. The
    picture is embedded in the layout, so it needs no file.
    """
    from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QPointF
    from qgis.core import QgsMapRendererSequentialJob, QgsMapSettings

    layer = QgsRasterLayer(LOCATOR_URL, "OpenStreetMap", "wms")
    if not layer.isValid():
        return ""
    width_px = int(LOCATOR_SIZE_MM[0] / 25.4 * LOCATOR_DPI)
    height_px = int(LOCATOR_SIZE_MM[1] / 25.4 * LOCATOR_DPI)
    area = QgsRectangle(main_extent)
    area.scale(LOCATOR_SCALE)
    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setDestinationCrs(crs)
    settings.setTransformContext(QgsProject.instance().transformContext())
    settings.setOutputSize(QSize(width_px, height_px))
    settings.setOutputDpi(LOCATOR_DPI)
    settings.setBackgroundColor(QColor("white"))
    settings.setExtent(area)
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    image = job.renderedImage()
    if image.isNull():
        return ""
    # Frame of the main map.
    to_pixel = settings.mapToPixel()
    top_left = to_pixel.transform(
        main_extent.xMinimum(), main_extent.yMaximum()
    )
    bottom_right = to_pixel.transform(
        main_extent.xMaximum(), main_extent.yMinimum()
    )
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(200, 0, 0), max(2.0, LOCATOR_DPI / 60.0)))
    painter.setBrush(QColor(255, 0, 0, 40))
    painter.drawRect(
        QRectF(
            QPointF(top_left.x(), top_left.y()),
            QPointF(bottom_right.x(), bottom_right.y()),
        )
    )
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data.toBase64()).decode("ascii")


def _build_print_layout(
    name,
    landscape,
    layers,
    legend_layers,
    extent,
    crs,
    description,
    credits,
    summary=None,
    base_map=None,
    paper="A4",
):
    """Print layout on ``paper``: the A-series map with blocks of
    information. The text keeps its size on every paper; the map and the
    room for the blocks grow with the page.

    Portrait analysis: landscape page, map on the left, the blocks on the
    right (title, description, legend, comment, scale bar and credits).
    Landscape analysis: portrait page, map on top; below it the title,
    description and comment on the left, the legend on the right, and the
    scale bar and credits along the bottom. Positions are computed so the
    blocks never run into each other.
    """
    from qgis.core import (
        QgsLayoutItemLabel,
        QgsLayoutItemLegend,
        QgsLayoutItemMap,
        QgsLayoutItemPicture,
        QgsFillSymbol,
        QgsLayoutItem,
        QgsLayoutItemScaleBar,
        QgsLayoutItemShape,
        QgsLayoutMeasurement,
        QgsLayoutPoint,
        QgsLayoutSize,
        QgsLayoutUtils,
        QgsLegendRenderer,
        QgsPrintLayout,
    )

    margin = 10.0
    gap = 4.0
    ratio = math.sqrt(2.0)
    layout = QgsPrintLayout(QgsProject.instance())
    layout.initializeDefaults()
    layout.setName(name)
    page = layout.pageCollection().page(0)
    short, long_ = (float(side) for side in PAPER_SIZES_MM[paper])
    if landscape:
        page_w, page_h = short, long_
        map_w = page_w - 2 * margin
        map_h = map_w / ratio
    else:
        page_w, page_h = long_, short
        map_h = page_h - 2 * margin
        map_w = map_h / ratio
    page.setPageSize(QgsLayoutSize(page_w, page_h))

    map_item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(map_item)
    map_item.attemptMove(QgsLayoutPoint(margin, margin))
    map_item.attemptResize(QgsLayoutSize(map_w, map_h))
    map_item.setCrs(crs)
    map_item.setLayers(list(layers))
    map_item.setKeepLayerSet(True)
    map_item.setFrameEnabled(True)
    map_item.zoomToExtent(extent)

    def text_label(text, size, x, y, width, bold=False, frame=False):
        """A label whose height fits its text, lines wrapped at ``width``."""
        item = QgsLayoutItemLabel(layout)
        item.setText(text)
        font = QFont()
        font.setPointSizeF(size)
        font.setBold(bold)
        try:
            from qgis.core import QgsTextFormat

            text_format = QgsTextFormat()
            text_format.setFont(font)
            text_format.setSize(size)
            item.setTextFormat(text_format)
        except (ImportError, AttributeError):
            item.setFont(font)
        inner = 0.0
        if frame:
            item.setFrameEnabled(True)
            item.setFrameStrokeWidth(QgsLayoutMeasurement(0.2))
            # Room inside the frame for the user's own text.
            inner = 3.0
        item.setMarginX(inner)
        item.setMarginY(inner)
        layout.addLayoutItem(item)
        height = _text_height_mm(text, size, width, bold=bold, inner=inner)
        item.attemptMove(QgsLayoutPoint(x, y))
        item.attemptResize(QgsLayoutSize(width, height))
        return item, height

    # --- the blocks -------------------------------------------------------
    if landscape:
        top = margin + map_h + gap
        left_x, left_w = margin, map_w * 0.55
        right_x = margin + left_w + 2 * gap
    else:
        top = margin
        left_x = margin + map_w + 8.0
        left_w = page_w - left_x - margin
        right_x = left_x
    bottom = page_h - margin

    # Scale bar inside the map, bottom right, on a white backing.
    scalebar = QgsLayoutItemScaleBar(layout)
    scalebar.setStyle("Single Box")
    scalebar.setLinkedMap(map_item)
    scalebar.applyDefaultSize()
    scalebar.setUnits(Qgis.DistanceUnit.Meters)
    scalebar.setUnitLabel("m")
    # Four segments right of 0 and two left of it, on every page.
    scalebar.setNumberOfSegments(4)
    scalebar.setNumberOfSegmentsLeft(2)
    scalebar.setHeight(1.5)
    line_symbol = (
        scalebar.lineSymbol().clone()
        if hasattr(scalebar, "lineSymbol")
        else None
    )
    if line_symbol is not None:
        line_symbol.setWidth(0.3)
        scalebar.setLineSymbol(line_symbol)
    scalebar.setBackgroundEnabled(True)
    scalebar.setBackgroundColor(QColor(255, 255, 255, 220))
    scalebar.setBoxContentSpace(1.5)
    layout.addLayoutItem(scalebar)
    scalebar.refreshItemSize()
    bar = scalebar.sizeWithUnits()
    inset = 4.0
    scalebar.attemptMove(
        QgsLayoutPoint(
            margin + map_w - inset - bar.width(),
            margin + map_h - inset - bar.height(),
        )
    )

    # North arrow inside the map, top left, on a see-through white disc.
    arrow_x, arrow_y, arrow_size = margin + inset + 2.0, margin + 5.0, 10.0
    disc_size = 14.0
    disc = QgsLayoutItemShape(layout)
    disc.setShapeType(QgsLayoutItemShape.Shape.Ellipse)
    disc.setSymbol(
        QgsFillSymbol.createSimple(
            {
                "color": "255,255,255,190",
                "outline_style": "no",
            }
        )
    )
    layout.addLayoutItem(disc)  # added first, so it lies under the arrow
    disc.attemptResize(QgsLayoutSize(disc_size, disc_size))
    offset = (disc_size - arrow_size) / 2.0
    disc.attemptMove(QgsLayoutPoint(arrow_x - offset, arrow_y - offset))
    north = QgsLayoutItemPicture(layout)
    _set_north_arrow_picture(north)
    north.setLinkedMap(map_item)
    # The arrow is narrower than its box: centre it, so it sits on the disc.
    north.setPictureAnchor(QgsLayoutItem.ReferencePoint.Middle)
    layout.addLayoutItem(north)
    north.attemptResize(QgsLayoutSize(arrow_size, arrow_size))
    north.attemptMove(QgsLayoutPoint(arrow_x, arrow_y))

    # The base map (``base_map``) is not weighed in whether colours mix, as
    # before; nor the analysis orthophotos, drawn as a base map is.
    beside_base_map = [
        layer
        for layer in layers
        if layer is not base_map
        and not layer.customProperty(ORTHOPHOTO_PROPERTY)
    ]
    # Slope on the map: its table. Otherwise the locator map (OSM), or the
    # elevation bands when there is no locator layer. A slope whose colours
    # mix with another layer's (the NAP colouring) has no table, as it has
    # no legend: its colours would not match the map.
    shown_slopes = [
        layer
        for layer in legend_layers
        if "slope_deg" in layer.source()
        and not _colour_mixing_layers(layer, beside_base_map)
    ]
    show_slope = bool(shown_slopes)
    if summary and shown_slopes:
        # The table in the classes of the slope on the map (the basic slope,
        # or the regional one with its own classes), not those of the
        # basic slope always.
        summary = _summary_for_slope(summary, shown_slopes[0])
    locator_png = ""
    if summary and not show_slope:
        locator_png = _locator_picture(map_item.extent(), map_item.crs())
    use_locator = bool(locator_png)
    if use_locator:
        credits = "\n".join(
            line
            for line in (
                credits,
                tr("Locator map: {}", "位置図：{}").format(LOCATOR_CREDIT),
            )
            if line
        )

    # Credits along the bottom.
    credits_item = None
    if credits:
        credits_item, credits_h = text_label(
            tr("Sources\n", "出典\n") + credits,
            7,
            left_x,
            0,
            page_w - margin - left_x,
        )
        credits_item.attemptMove(QgsLayoutPoint(left_x, bottom - credits_h))
        bottom -= credits_h + 2.0

    # Title, description and comment.
    cursor = top
    _title, title_h = text_label(name, 15, left_x, cursor, left_w, bold=True)
    cursor += title_h + 1.0
    if description:
        _desc, desc_h = text_label(description, 7.5, left_x, cursor, left_w)
        cursor += desc_h + gap
    comment_h = 22.0
    comment_w = left_w
    comment_y = bottom - comment_h
    comment, _h = text_label(
        tr("Comment", "コメント"), 8, left_x, comment_y, comment_w, frame=True
    )
    comment.attemptResize(QgsLayoutSize(comment_w, comment_h))
    comment.setId(tr("Comment", "コメント"))
    if landscape:
        legend_top, legend_bottom = top, bottom
    else:
        legend_top, legend_bottom = cursor, comment_y - gap

    # Legend in the space left: the lines (contours, catchments, valley flow)
    # in the left column, the slope in the right; one column when that is
    # not wide enough. The classes of published data (areas filled or
    # hatched) go on the data sheet after the page, whatever is drawn with
    # them.
    sheet_layers = []
    lines = []
    areas = []
    for layer in legend_layers:
        if _paints_areas(layer):
            sheet_layers.append(layer)
            continue
        if not _mixes_colours(layer):
            if (
                layer.type() == Qgis.LayerType.Vector
                or _file_name(layer) == VALLEY_FLOW_FILE
            ):
                lines.append(layer)
            continue
        covering = _colour_mixing_layers(layer, beside_base_map)
        if covering:
            # Its colours mix with theirs on the map (the NAP colouring over
            # the slope): its legend would not match what is seen.
            _layout_log(
                "Legend: {} left out, drawn with {}".format(
                    layer.name(), ", ".join(other.name() for other in covering)
                )
            )
            continue
        # CS Map and DEM have no legend worth printing (bands).
        if "slope_deg" in layer.source():
            areas.append(layer)
    valley_note = (
        tr(
            "Blue areas: valleys stressed by the CS Valley. The colours "
            "there do not match the legend.",
            "青い所は沢地形の強調です。\n"
            "その部分の色は凡例と合いません。",
        )
        if any(_file_name(layer) in CS_VALLEY_FILES for layer in layers)
        else ""
    )
    room_w = page_w - margin - right_x
    if summary and not landscape:
        room_w -= SUMMARY_ROOM_W + 3 * gap  # the summary beside it
    room_h = legend_bottom - legend_top

    legend = QgsLayoutItemLegend(layout)
    # One item, filled again for each try: an item left out of the layout
    # is not safe to delete with it.
    layout.addLayoutItem(legend)
    legend.setTitle(tr("Legend", "凡例"))
    _small_legend(legend)
    legend.setLinkedMap(map_item)
    legend.setAutoUpdateModel(False)

    def fill_legend(shown_lines, shown_areas, columns):
        """Fill the legend; (width, height, height of the note under it,
        whether it all fits)."""
        item = legend
        root = item.model().rootGroup()
        root.clear()
        for layer in shown_lines:
            _add_legend_layer(item, root.addLayer(layer), layer)
        for index, layer in enumerate(shown_areas):
            node = root.addLayer(layer)
            _add_legend_layer(item, node, layer)
            if index == 0 and columns > 1:
                node.setCustomProperty("legend/column-break", "1")
        item.setColumnCount(columns)
        item.setSplitLayer(False)
        # The item's own size is only known once drawn; measure it here.
        context = QgsLayoutUtils.createRenderContextForLayout(layout, None)
        size = QgsLegendRenderer(
            item.model(), item.legendSettings()
        ).minimumSize(context)
        width, height = size.width(), size.height()
        note = 0.0
        if valley_note and shown_areas:
            width = max(width, min(room_w, VALLEY_NOTE_MIN_W))
            note = _text_height_mm(valley_note, 7, width) + 1.0
        return (
            width, height, note, width <= room_w and height + note <= room_h
        )

    has_legend = bool(lines or areas)
    legend_w = legend_h = note_h = 0.0
    if has_legend:
        fits = False
        if lines and areas:
            legend_w, legend_h, note_h, fits = fill_legend(lines, areas, 2)
        if not fits:
            legend_w, legend_h, note_h, fits = fill_legend(lines, areas, 1)
    if not has_legend:
        layout.removeLayoutItem(legend)
        legend_w = legend_h = 0.0
    else:
        legend.attemptMove(QgsLayoutPoint(right_x, legend_top))
        legend.adjustBoxSize()
        _layout_log(
            "Legend: {} column(s), {:.1f} x {:.1f} mm, room {:.1f} x "
            "{:.1f} mm".format(
                legend.columnCount(), legend_w, legend_h, room_w, room_h
            )
        )
        if note_h:
            text_label(
                valley_note, 7, right_x, legend_top + legend_h + 1.0, legend_w
            )
            legend_h += note_h
    summary_bottom = comment_y - gap
    if landscape:
        # The comment goes under the legend when it fits there, leaving the
        # left column to the summary.
        right_w = page_w - margin - right_x
        if (
            legend_top
            + legend_h
            + gap
            + comment_h
            <= bottom
        ):
            comment.attemptMove(QgsLayoutPoint(right_x, bottom - comment_h))
            comment.attemptResize(QgsLayoutSize(right_w, comment_h))
            summary_bottom = bottom

    # Summary of the area: right of the legend (landscape page) or under
    # the description (portrait page). Left out when it does not fit.
    if summary:
        if not has_legend:
            legend_w = -3 * gap
        if landscape:
            box_x, box_y, box_w = left_x, cursor, left_w
            box_bottom = summary_bottom
        else:
            box_x = right_x + legend_w + 3 * gap
            box_y, box_w = legend_top, page_w - margin - box_x
            box_bottom = legend_bottom
        placed_locator = False
        _layout_log(
            "Area summary: {} page, box x {:.1f} y {:.1f} mm, width {:.1f} mm "
            "(legend {:.1f} mm), bottom {:.1f} mm".format(
                "landscape" if landscape else "portrait",
                box_x,
                box_y,
                box_w,
                legend_w,
                box_bottom,
            )
        )
        if box_w < SUMMARY_MIN_W:
            _layout_log(
                "Area summary: not placed, the box is under {:g} mm "
                "wide".format(SUMMARY_MIN_W)
            )
        else:
            placed_locator = _add_area_summary(
                layout,
                summary,
                box_x,
                box_y,
                box_w,
                box_bottom,
                text_label,
                show_slope,
                _location_text(map_item),
                locator_png if use_locator else None,
            )
        if use_locator and not placed_locator and credits_item is not None:
            # No locator on the page after all: drop its credit line.
            locator_credit = tr("Locator map: {}", "位置図：{}").format(
                LOCATOR_CREDIT
            )
            credits_item.setText(
                credits_item.text().replace("\n" + locator_credit, "")
            )
    if sheet_layers:
        _add_data_sheet(
            layout,
            map_item,
            sheet_layers,
            name,
            page_w,
            page_h,
            margin,
            text_label,
        )
    return layout


def _file_name(layer):
    """The name of the file a layer reads."""
    return os.path.basename(layer.source().split("|")[0])


def _colour_mixing_layers(layer, layers):
    """The other layers on the map whose colours mix with ``layer``'s (see
    _mixes_colours)."""
    return [
        other
        for other in layers
        if other is not layer and _mixes_colours(other)
    ]


def _mixes_colours(layer):
    """Whether a layer's colours mix with others' on the map: rasters and
    filled areas, but not the hillshade (it only darkens), the valley flow
    (thin lines along the valleys, the rest not drawn), the CS Valley (it
    stresses the valleys: the legend says so, CS_VALLEY_FILES) nor lines,
    points and areas drawn as outlines or hatched only (the catchments, the
    German tree species: what is under them shows between the lines)."""
    if layer.customProperty(OUTPUT_KEY_PROPERTY, "") == "hillshade" or (
        _file_name(layer)
        in ("hillshade.tif", VALLEY_FLOW_FILE) + CS_VALLEY_FILES
    ):
        return False
    if layer.type() == Qgis.LayerType.Vector:
        if layer.geometryType() != Qgis.GeometryType.Polygon:
            return False
        symbols = _symbols(layer)
        if symbols and all(not _symbol_fills(symbol) for symbol in symbols):
            return False
    return True


def _symbols(layer):
    """The symbols a vector layer is drawn with."""
    from qgis.core import QgsRenderContext

    renderer = layer.renderer()
    return (
        renderer.symbols(QgsRenderContext()) if renderer is not None else []
    )


def _paints_areas(layer):
    """Whether a layer is polygons filled or hatched (published data: the
    forest mesh, the tree species, ...), not outlines only."""
    return (
        layer.type() == Qgis.LayerType.Vector
        and layer.geometryType() == Qgis.GeometryType.Polygon
        and any(_symbol_fills(symbol, True) for symbol in _symbols(layer))
    )


def _blends(layer):
    """Whether what is under a layer's fills shows through them (its colours
    on the map are then not quite those of its legend)."""
    normal = QPainter.CompositionMode.CompositionMode_SourceOver
    return _mixes_colours(layer) and (
        layer.blendMode() != normal
        or layer.opacity() < 1.0
        or any(
            symbol.opacity() < 1.0
            or any(
                part.layerType() == "SimpleFill"
                and 0 < part.fillColor().alpha() < 255
                for part in symbol.symbolLayers()
            )
            for symbol in _symbols(layer)
        )
    )


def _symbol_fills(symbol, hatched=False):
    """Whether a fill symbol paints its inside; ``hatched``: a hatching
    counts too."""
    for index in range(symbol.symbolLayerCount()):
        symbol_layer = symbol.symbolLayer(index)
        color = (
            symbol_layer.fillColor()
            if hasattr(symbol_layer, "fillColor")
            else None
        )
        if symbol_layer.layerType() == "SimpleFill":
            if (
                symbol_layer.brushStyle() != Qt.BrushStyle.NoBrush
                and color is not None
                and color.alpha() > 0
            ):
                return True
        elif symbol_layer.layerType() == "LinePatternFill":
            if hatched:
                return True
        elif symbol_layer.layerType() not in (
            "SimpleLine",
            "GeometryGenerator",
            "MarkerLine",
            "HashedLine",
        ):
            return True
        elif symbol_layer.layerType() == "GeometryGenerator":
            sub = symbol_layer.subSymbol()
            if (
                sub is not None
                and sub.type() == Qgis.SymbolType.Fill
                and _symbol_fills(sub, hatched)
            ):
                return True
    return False


def _legend_keys_on_map(layer, map_item):
    """The legend keys (rules) of the vector layer's features within the
    layout map, or None when they cannot be worked out."""
    from qgis.core import (
        QgsCoordinateTransform,
        QgsExpressionContextUtils,
        QgsFeatureRequest,
        QgsRenderContext,
    )

    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if renderer is None:
        return None
    try:
        transform = QgsCoordinateTransform(
            map_item.crs(), layer.crs(), QgsProject.instance()
        )
        extent = transform.transformBoundingBox(map_item.extent())
        context = QgsRenderContext()
        context.expressionContext().appendScopes(
            QgsExpressionContextUtils.globalProjectLayerScopes(layer)
        )
        renderer = renderer.clone()
        renderer.startRender(context, layer.fields())
        keys = set()
        request = QgsFeatureRequest().setFilterRect(extent)
        for feature in layer.getFeatures(request):
            context.expressionContext().setFeature(feature)
            keys.update(renderer.legendKeysForFeature(feature, context))
        renderer.stopRender(context)
        return keys
    except Exception as error:  # noqa: BLE001 - the whole legend then
        _layout_log(
            "Data sheet: classes on the map not worked out: {}".format(error)
        )
        return None


def _legend_keys(legend, node):
    """The classes (rule keys) of a legend layer, in the legend's order."""
    from qgis.core import QgsLayerTreeModelLegendNode

    return [
        legend_node.data(
            QgsLayerTreeModelLegendNode.LegendNodeRoles.RuleKeyRole
        )
        for legend_node in legend.model().layerLegendNodes(node)
    ]


def _add_data_sheet(
    layout, map_item, layers, name, page_w, page_h, margin, text_label
):
    """Pages after the map with the legends of the published data on it (the
    tree species, the forest mesh, ...): only the classes on the map, in two
    columns where they are narrow enough (more when the page needs them).
    The layers share a page; one without room goes on the next, and one
    longer than a page is continued."""
    from qgis.core import (
        QgsLayoutItemLegend,
        QgsLayoutItemPage,
        QgsLayoutPoint,
        QgsLayoutSize,
        QgsLayoutUtils,
        QgsLegendRenderer,
        QgsMapLayerLegendUtils,
    )

    on_map = {layer.id(): _legend_keys_on_map(layer, map_item)
              for layer in layers}
    # (None: not worked out, all its classes.)
    waiting = [
        (layer, None) for layer in layers if on_map[layer.id()] != set()
    ]
    blended = [
        layer.name() for layer, _keys in waiting if _blends(layer)
    ]
    note = (
        tr(
            "{}: drawn over other maps, its colours on the map differ a "
            "little from these.",
            "{}：地図では下の図と色が重なるため、この色と少し違って見えます。",
        ).format(tr(", ", "、").join(blended))
        if blended
        else ""
    )
    context = QgsLayoutUtils.createRenderContextForLayout(layout, None)
    room_w = page_w - 2 * margin

    def fill(legend, parts, columns, split):
        """The legend with ``parts`` [(layer, classes or None)], ``split``:
        a layer may go on in the next column; (width, height, the classes of
        the last layer)."""
        root = legend.model().rootGroup()
        root.clear()
        keys = []
        for layer, wanted in parts:
            node = root.addLayer(layer)
            _add_legend_layer(legend, node, layer)
            every = _legend_keys(legend, node)
            if wanted is None:
                shown = on_map[layer.id()]
                wanted = [
                    key for key in every if shown is None or key in shown
                ]
            keys = wanted
            QgsMapLayerLegendUtils.setLegendNodeOrder(
                node, [every.index(key) for key in wanted]
            )
            legend.model().refreshLayerLegend(node)
        legend.setColumnCount(columns)
        legend.setSplitLayer(split)
        size = QgsLegendRenderer(
            legend.model(), legend.legendSettings()
        ).minimumSize(context)
        return size.width(), size.height(), keys

    def fit(legend, parts, room_h):
        """The (columns, split) that hold ``parts``: the fewest columns from
        two, each layer whole in one when possible (None: none do)."""
        for columns in (2, 3, 4, 1):
            for split in (False, True) if len(parts) > 1 else (True,):
                width, height, _keys = fill(legend, parts, columns, split)
                if width <= room_w and height <= room_h:
                    return columns, split
        return None

    while waiting:
        page = QgsLayoutItemPage(layout)
        page.setPageSize(QgsLayoutSize(page_w, page_h))
        layout.pageCollection().addPage(page)
        index = layout.pageCollection().pageCount() - 1
        top = margin
        for text, size, bold in (
            (tr("Legend: {}", "凡例：{}").format(name), 12, True),
            (note, 8, False),
        ):
            if text:
                label, height = text_label(
                    text, size, margin, top, room_w, bold=bold
                )
                label.attemptMove(QgsLayoutPoint(margin, top), page=index)
                top += height + 1.0
        top += 2.0
        room_h = page_h - margin - top
        legend = QgsLayoutItemLegend(layout)
        # In the layout from the start: an item left out of it is not safe
        # to delete with it.
        layout.addLayoutItem(legend)
        legend.setTitle("")
        _small_legend(legend)
        legend.setColumnSpace(12.0)
        legend.setLinkedMap(map_item)
        legend.setAutoUpdateModel(False)

        parts, shape = [], (1, False)
        while waiting:
            tried = fit(legend, parts + waiting[:1], room_h)
            if not tried:
                break
            parts.append(waiting.pop(0))
            shape = tried
        if not parts:
            # One layer longer than a page: as many classes as fit (at least
            # one), the rest on the next page.
            layer, wanted = waiting.pop(0)
            _width, _height, keys = fill(legend, [(layer, wanted)], 1, False)
            low, high = 1, len(keys)
            while low < high:
                middle = (low + high + 1) // 2
                if fit(legend, [(layer, keys[:middle])], room_h):
                    low = middle
                else:
                    high = middle - 1
            parts = [(layer, keys[:low])]
            shape = fit(legend, parts, room_h) or (1, False)
            if keys[low:]:
                waiting.insert(0, (layer, keys[low:]))
        width, height, _keys = fill(legend, parts, *shape)
        legend.attemptMove(QgsLayoutPoint(margin, top), page=index)
        legend.adjustBoxSize()
        _layout_log(
            "Data sheet: page {}, {}, {} column(s), {:.1f} x {:.1f} mm, room "
            "{:.1f} x {:.1f} mm".format(
                index + 1,
                ", ".join(layer.name() for layer, _keys in parts),
                shape[0],
                width,
                height,
                room_w,
                room_h,
            )
        )


def _add_area_summary(
    layout,
    summary,
    x,
    y,
    width,
    bottom,
    text_label,
    show_slope=True,
    location="",
    locator=None,
):
    """Heading, numbers and a table or the locator map, if they fit.

    The slope class table when the slope is on the map; otherwise the
    locator map (``locator`` = PNG in base64), or the elevation band table
    when there is no locator.
    """
    from qgis.core import QgsLayoutUtils, QgsTableCell, QgsTextFormat

    def text_format(size, bold=False):
        font = QFont()
        font.setPointSizeF(size)
        font.setBold(bold)
        result = QgsTextFormat()
        result.setFont(font)
        result.setSize(size)
        return result

    rows = []
    colors = []
    if show_slope:
        first_header = tr("Slope (°)", "傾斜（°）")
        for index, item in enumerate(summary["slope_classes"]):
            color = (
                item.get("color")
                or SLOPE_COLORS[min(index, len(SLOPE_COLORS) - 1)]
            )
            colors.append(color)
            label_cell = QgsTableCell(item["label"])
            label_cell.setBackgroundColor(QColor(color))
            rows.append(
                [
                    label_cell,
                    QgsTableCell("{:,.2f}".format(item["area_ha"])),
                    QgsTableCell("{:.1f}".format(item["percent"])),
                ]
            )
    else:
        first_header = tr("Elevation (m)", "標高（m）")
        for item in summary.get("elevation_bands") or []:
            rows.append(
                [
                    QgsTableCell(item["label"]),
                    QgsTableCell("{:,.2f}".format(item["area_ha"])),
                    QgsTableCell("{:.1f}".format(item["percent"])),
                ]
            )

    # QGIS gives a table no height before a frame holds it; work it out from
    # the rows (header + classes) and the font.
    def table_height(size):
        font = QFont()
        font.setPointSizeF(size)
        # Measured: a row is the font height plus the two cell margins.
        row = QgsLayoutUtils.fontHeightMM(font) + 2 * 0.8 + 0.1
        return row, row * (len(rows) + 1) + 1.0

    table_size = 7.5
    row_h, table_h = table_height(table_size)
    table_w = min(width, 80.0)

    heading = tr("Summary of the area", "範囲の要約")
    numbers = _summary_text(summary, show_slope, location)
    heading_h = _text_height_mm(heading, 9, width, bold=True)
    numbers_h = _text_height_mm(numbers, 7.5, width)
    # The locator shrinks to the room left (not below 30 mm high); when it
    # does not fit, the elevation table is used instead.
    room = bottom - (y + heading_h + numbers_h + 1.0)
    locator_w = min(width, LOCATOR_SIZE_MM[0])
    locator_h = locator_w * LOCATOR_SIZE_MM[1] / LOCATOR_SIZE_MM[0]
    if locator is not None and room < locator_h:
        locator_h = room
        locator_w = locator_h * LOCATOR_SIZE_MM[0] / LOCATOR_SIZE_MM[1]
    if locator is not None and locator_h < 30.0:
        locator = None
    # Too high for the room (under the description on a portrait
    # page): the same table turned on its side, the classes across in three
    # rows (classes, area, share), the whole width; smaller type only after
    # that, down to 6 pt (fonts measure a little larger on some systems).
    horizontal = False
    if (
        locator is None
        and rows
        and room < table_h
        and len(rows) <= HORIZONTAL_TABLE_CLASSES
    ):
        horizontal = True
        table_w = width
        for size in (7.5, 7.0, 6.5, 6.0):
            row_h = table_height(size)[0]
            table_size, table_h = size, row_h * 3 + 1.0
            if table_h <= room:
                break
    block_h = locator_h if locator is not None else (table_h if rows else 0.0)
    _layout_log(
        "Area summary: {}, {} rows, heading {:.1f} mm, numbers {:.1f} mm, "
        'row {:.2f} mm, table {:.1f} mm ({:g} pt), block {:.1f} '
        'mm, room {:.1f} mm'.format(
            "locator map"
            if locator is not None
            else ("slope table" if show_slope else "elevation table")
            + (" (across)" if horizontal else ""),
            len(rows),
            heading_h,
            numbers_h,
            row_h,
            table_h,
            table_size,
            block_h,
            room,
        )
    )
    # Nothing is created unless it all fits: a table made for the layout but
    # never added to it crashes QGIS when the layout is deleted.
    if room < block_h:
        _layout_log(
            "Area summary: not placed, the block does not fit the room"
        )
        return False
    text_label(heading, 9, x, y, width, bold=True)
    y += heading_h
    text_label(numbers, 7.5, x, y, width)
    y += numbers_h + 1.0
    if locator is not None:
        _add_locator_picture(layout, locator, x, y, locator_w, locator_h)
        return True
    if not rows:
        return False

    try:
        if horizontal:
            rows = _across(
                rows, colors, first_header, text_format(table_size, bold=True)
            )
        _add_summary_table(
            layout,
            rows,
            first_header,
            x,
            y,
            table_w,
            table_h,
            text_format,
            table_size,
            horizontal=horizontal,
        )
    # log, the rest of the layout stays
    except Exception as error:  # noqa: BLE001
        _layout_log(
            "Area summary: the table could not be made: {}".format(error)
        )
    return False


# Classes that still fit across a column of the page (with the row names).
HORIZONTAL_TABLE_CLASSES = 8


def _across(rows, colors, first_header, bold_format):
    """The table's rows ([label, area, share] per class) turned on their
    side: a row of the classes (coloured as on the map), one of the areas
    and one of the shares, each led by its name in bold."""
    from qgis.core import QgsTableCell

    names = [
        first_header,
        tr("Area (ha)", "面積（ha）"),
        tr("Share (%)", "割合（%）"),
    ]
    across = []
    for index, name in enumerate(names):
        head = QgsTableCell(name)
        head.setTextFormat(bold_format)
        line = [head]
        for position, row in enumerate(rows):
            cell = QgsTableCell(row[index].content())
            if index == 0 and position < len(colors):
                cell.setBackgroundColor(QColor(colors[position]))
            line.append(cell)
        across.append(line)
    return across


def _add_summary_table(
    layout,
    rows,
    first_header,
    x,
    y,
    table_w,
    table_h,
    text_format,
    size=7.5,
    horizontal=False,
):
    """The summary table in a frame at (x, y); ``horizontal``: ``rows`` are
    already turned on their side (see _across), shown without a header."""
    from qgis.core import (
        QgsLayoutFrame,
        QgsLayoutItemManualTable,
        QgsLayoutPoint,
        QgsLayoutSize,
        QgsLayoutTableColumn,
    )

    table = QgsLayoutItemManualTable.create(layout)
    layout.addMultiFrame(table)
    table.setTableContents(rows)
    table.setContentTextFormat(text_format(size))
    margin = 0.8
    table.setCellMargin(margin)
    columns = len(rows[0])
    # Column widths are for the text: the cell margins and the grid lines
    # come on top. Take them off, so the table keeps to ``table_w``.
    text_w = (
        table_w
        - columns * 2 * margin
        - (columns + 1) * table.gridStrokeWidth()
    )
    if horizontal:
        table.setIncludeTableHeader(False)
        first = text_w * 0.2
        other = (text_w - first) / (columns - 1)
        table.setHeaders(
            [QgsLayoutTableColumn("") for _column in range(columns)]
        )
        table.setColumnWidths([first] + [other] * (columns - 1))
    else:
        table.setIncludeTableHeader(True)
        table.setHeaders(
            [
                QgsLayoutTableColumn(first_header),
                QgsLayoutTableColumn(tr("Area (ha)", "面積（ha）")),
                QgsLayoutTableColumn(tr("Share (%)", "割合（%）")),
            ]
        )
        table.setHeaderTextFormat(text_format(size, bold=True))
        table.setColumnWidths([text_w * 0.36, text_w * 0.32, text_w * 0.32])
    frame = QgsLayoutFrame(layout, table)
    frame.attemptMove(QgsLayoutPoint(x, y))
    frame.attemptResize(QgsLayoutSize(table_w, table_h))
    table.addFrame(frame)
    size = frame.sizeWithUnits()
    _layout_log(
        "Area summary: table placed, frame {:.1f} x {:.1f} mm, {} frame(s), "
        "table height {:.1f} mm".format(
            size.width(),
            size.height(),
            len(table.frames()),
            table.totalSize().height(),
        )
    )


def _layout_log(message):
    """A line in the plugin's log tab about the print layout (to see on any PC
    why a part of it is or is not placed)."""

    QgsMessageLog.logMessage(message, PLUGIN_NAME, Qgis.MessageLevel.Info)


def _set_north_arrow_picture(item):
    """Japanese display: the Japanese-style north mark drawn for the plugin,
    embedded in the layout (no file needed). Otherwise the QGIS default."""

    path = os.path.join(os.path.dirname(__file__), "images", "north_jp.svg")
    if is_japanese() and os.path.isfile(path):
        import base64

        with open(path, "rb") as stream:
            data = base64.b64encode(stream.read()).decode("ascii")
        picture_format = getattr(Qgis, "PictureFormat", None)
        if picture_format is not None:
            item.setPicturePath("base64:" + data, picture_format.SVG)
        else:
            item.setPicturePath("base64:" + data)
        return
    item.setPicturePath(":/images/north_arrows/layout_default_north_arrow.svg")


def _add_locator_picture(layout, png_base64, x, y, width, height):
    """The locator map, embedded in the layout as a picture."""
    from qgis.core import QgsLayoutItemPicture, QgsLayoutPoint, QgsLayoutSize

    item = QgsLayoutItemPicture(layout)
    picture_format = getattr(Qgis, "PictureFormat", None)
    if picture_format is not None:
        item.setPicturePath("base64:" + png_base64, picture_format.Raster)
    else:
        item.setPicturePath("base64:" + png_base64)
    item.setResizeMode(QgsLayoutItemPicture.ResizeMode.Zoom)
    item.setFrameEnabled(True)
    layout.addLayoutItem(item)
    item.attemptMove(QgsLayoutPoint(x, y))
    item.attemptResize(QgsLayoutSize(width, height))
    item.setId(tr("Locator map", "位置図"))


def _text_height_mm(text, size, width, bold=False, inner=0.0):
    """Height of a layout label for this text, lines wrapped at ``width``."""
    from qgis.core import QgsLayoutUtils

    font = QFont()
    font.setPointSizeF(size)
    font.setBold(bold)
    text_width = max(1.0, width - 2 * inner - 1.0)
    rows = sum(
        max(1, math.ceil(QgsLayoutUtils.textWidthMM(font, line) / text_width))
        for line in text.split("\n")
    )
    return QgsLayoutUtils.fontHeightMM(font) * 1.25 * rows + 2 * inner + 1.0


def _small_legend(legend):
    """Legend type close to the description and the credits (QGIS's default
    16 pt title and 12 pt entries made it as tall as the page and pushed out
    the area summary), with smaller samples."""
    from qgis.core import QgsLegendStyle

    for style, size, bold in (
        (QgsLegendStyle.Style.Title, 10.0, True),
        (QgsLegendStyle.Style.Group, 8.0, True),
        (QgsLegendStyle.Style.Subgroup, 8.0, True),
        (QgsLegendStyle.Style.SymbolLabel, 7.5, False),
    ):
        legend_style = legend.style(style)
        text_format = legend_style.textFormat()
        font = text_format.font()
        font.setBold(bold)
        text_format.setFont(font)
        text_format.setSize(size)
        legend_style.setTextFormat(text_format)
        legend.setStyle(style, legend_style)
    # Closer rows (QGIS's default spacing is for 12 pt entries).
    for style, top in (
        (QgsLegendStyle.Style.Group, 2.0),
        (QgsLegendStyle.Style.Subgroup, 2.0),
        (QgsLegendStyle.Style.Symbol, 1.2),
        (QgsLegendStyle.Style.SymbolLabel, 1.2),
    ):
        legend_style = legend.style(style)
        legend_style.setMargin(QgsLegendStyle.Side.Top, top)
        legend.setStyle(style, legend_style)
    title = legend.style(QgsLegendStyle.Style.Title)
    title.setMargin(QgsLegendStyle.Side.Bottom, 1.5)
    legend.setStyle(QgsLegendStyle.Style.Title, title)
    legend.setSymbolWidth(6.0)
    legend.setSymbolHeight(3.0)


def _add_legend_layer(legend, node, layer):
    """Tidy one layer of the layout legend.

    Drops the band name a raster legend starts with, and draws line samples
    thicker so thin map lines (contours) can be seen in the legend.
    """
    from qgis.core import QgsMapLayerLegendUtils

    model = legend.model()
    nodes = model.layerLegendNodes(node)
    if layer.type() == Qgis.LayerType.Raster and len(nodes) > 1:
        # The band name is a plain text node before the colour entries.
        if type(nodes[0]).__name__ == "QgsSimpleLegendNode":
            QgsMapLayerLegendUtils.setLegendNodeOrder(
                node, list(range(1, len(nodes)))
            )
    elif layer.type() == Qgis.LayerType.Vector:
        for index, legend_node in enumerate(nodes):
            symbol_node = getattr(legend_node, "symbol", None)
            symbol = symbol_node() if callable(symbol_node) else None
            if symbol is None or symbol.type() != Qgis.SymbolType.Line:
                continue
            thicker = symbol.clone()
            thicker.setWidth(max(0.5, thicker.width() * 3.0))
            thicker.setOpacity(1.0)
            QgsMapLayerLegendUtils.setLegendNodeCustomSymbol(
                node, index, thicker
            )
    model.refreshLayerLegend(node)


def _rectangle_values(rectangle):
    return [
        rectangle.xMinimum(),
        rectangle.yMinimum(),
        rectangle.xMaximum(),
        rectangle.yMaximum(),
    ]


def _write_layout_record(folder, values):
    """The record the layer panel menu reads to make the print layout."""

    record = {
        "format": "qlae-layout-record",
        "format_version": 1,
        "plugin_version": _plugin_version(),
    }
    record.update(values)
    with open(
        os.path.join(folder, packages.LAYOUT_RECORD_NAME),
        "w",
        encoding="utf-8",
    ) as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)


def _retry_while_locked(operation, seconds=10.0):
    """Run ``operation`` (a file swap or removal), again while the file is
    still held.

    On Windows a ZIP whose layers were just removed can stay locked for a
    moment (QGIS letting go of it, or a virus scanner or a sync client
    looking at it): the swap is refused ("access denied") and succeeds a
    little later. Between tries the events are handled, but not the user's
    input (the analysis's layers are out while this runs).
    """

    deadline = time.monotonic() + seconds
    waiting = False
    try:
        while True:
            try:
                return operation()
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
            if not waiting:
                waiting = True
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            QCoreApplication.sendPostedEvents(
                None, QEvent.Type.DeferredDelete
            )
            pause = time.monotonic() + 0.2
            while time.monotonic() < pause:
                QCoreApplication.processEvents(
                    QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 50
                )
                time.sleep(0.02)
    finally:
        if waiting:
            QApplication.restoreOverrideCursor()


def _layer_member(layer, package_path):
    """The ZIP member a managed layer reads (outputs/contours.gpkg, ...)."""

    prefix = packages.vsi_path(package_path, "")
    source = layer.source().split("|", 1)[0].replace("\\", "/")
    return (
        source[len(prefix):].lstrip("/")
        if source.startswith(prefix.rstrip("/"))
        else ""
    )


def _fit_geopdf_dem(path, crs, extent=None):
    """The DEM for the GeoPDF written out of the ZIP (``path``), fitted to
    the preview; its path.

    The analysis wrote it over the preview at run time, in the preview's
    CRS, and analysis management shows that same view, so it is kept as it
    is. Only when the project's CRS (the preview's) has changed since is it
    warped to the new CRS over the preview (no network here: no new GSI
    data, the cells come from the DEM in the ZIP).
    """

    crs_wkt = gdal_wkt(crs)
    bounds = None
    if extent is not None and not extent.isEmpty():
        bounds = (
            extent.xMinimum(),
            extent.yMinimum(),
            extent.xMaximum(),
            extent.yMaximum(),
        )
    if result_writer.covers(path, crs_wkt, bounds):
        return path
    rewritten = path + ".new.tif"
    result_writer.save_geopdf_dem(path, rewritten, crs_wkt, bounds=bounds)
    os.replace(rewritten, path)
    return path


def _extract_analysis_files(package_path, manifest, folder):
    """Write the data files of the analysis to ``folder``; {member: path}."""

    members = [
        member
        for key, member in (manifest.get("outputs") or {}).items()
        if member and not key.endswith("_style")
    ]
    # The regional analysis's files (a style-only layer reads a basic file).
    for item in (manifest.get("regional") or {}).get("layers") or []:
        if item.get("member") and item["member"] not in members:
            members.append(item["member"])
    os.makedirs(folder, exist_ok=True)
    written = {}
    with zipfile.ZipFile(package_path) as archive:
        names = set(archive.namelist())
        for member in members:
            path = os.path.join(folder, os.path.basename(member))
            with archive.open(member) as source, open(path, "wb") as target:
                shutil.copyfileobj(source, target)
            # The mask of an image (VIRTUAL SHIZUOKA orthophoto): its style
            # reads it as the transparency band, and draws nothing without.
            if member + ".msk" in names:
                with archive.open(member + ".msk") as source, open(
                    path + ".msk", "wb"
                ) as target:
                    shutil.copyfileobj(source, target)
            written[member] = path
    return written


def _spaced_lines(text):
    """Plain text as rich text with room between the lines (1.5 times), for
    a QMessageBox set to rich text."""

    lines = "<br>".join(html.escape(line) for line in text.split("\n"))
    return '<p style="line-height:150%">{}</p>'.format(lines)


def _keep_message_lines(box):
    """Keep each line of a QMessageBox's text on one line.

    QMessageBox picks its own width and wraps the text; its text labels get
    the width of their longest line. The labels are found by Qt's internal
    names; if a Qt version names them differently, the box simply keeps its
    standard wrapping.
    """

    labels = [
        label
        for label in (
            box.findChild(QLabel, "qt_msgbox_label"),
            box.findChild(QLabel, "qt_msgbox_informativelabel"),
        )
        if label is not None
    ]
    if labels:
        longest = max(
            label.fontMetrics().horizontalAdvance(line)
            for label in labels
            for line in label.text().split("\n")
        )
        for label in labels:
            label.setMinimumWidth(longest + 8)


def _is_plain_wms(layer):
    """A WMS layer fetched as whole images (not XYZ or WMTS tiles)."""

    if layer is None or layer.providerType() != "wms":
        return False
    source = layer.source()
    return "type=xyz" not in source and "tileMatrixSet=" not in source


def _shown_in_layer_panel(layer):
    """The layer if the QGIS layer panel shows it (parents included)."""

    if layer is None:
        return None
    node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
    return layer if node is not None and node.isVisible() else None


# Progress messages of the analysis job (English, from the worker thread) in
# Japanese: fixed messages, then messages with numbers or names in them.
_TERRAIN_MESSAGES_JA = {
    "Preparing the kept DEM tiles...": "保存してあるDEMのタイルを準備しています…",
    "Regional analysis...": "地域の解析をしています…",
    "Creating CS Valley...": "CS Valleyを作成しています…",
    "Creating the valley flow...": "沢の成立を作成しています…",
    "Preparing DEM...": "DEMを準備しています…",
    "Creating hillshade...": "陰影起伏を作成しています…",
    "Creating slope...": "傾斜を作成しています…",
    "Creating CS Map...": "CS立体図を作成しています…",
    "Creating catchments...": "流域範囲を作成しています…",
    "Creating contours...": "等高線を作成しています…",
    "Writing analysis package...": "解析ZIPを保存しています…",
    "Contours: smoothing the DEM...": "等高線：DEMをなめらかにしています…",
    "Contours: tracing lines...": "等高線：線を引いています…",
    "Contours: rounding lines...": "等高線：線を丸めています…",
    ('Catchments: computing '
     'flow (GRASS r.watershed, '
     'MFD)...'): "流域範囲：流れを計算しています（GRASS r.watershed・MFD）…",
    "Catchments: making polygons...": "流域範囲：ポリゴンを作っています…",
    "Catchments: labelling the catchments…": "流域範囲：流域を分けています…",
    ('Catchments: GRASS could not '
     'run; computing in the '
     'plugin...'): "流域範囲：GRASSを実行できなかったため、プラグイン内で計算します…",
    "Catchments: rounding the boundaries...": "流域範囲：境界を丸めています…",
    "Combining…": "タイルをまとめています…",
    "Checking LINZ tile index…": "LINZのタイルの一覧を確認しています…",
    ('Checking the Rhineland-Palatinate '
     'tile list…'): "ラインラント＝プファルツ州のタイルの一覧を確認しています…",
}
_TERRAIN_PATTERNS_JA = (
    (
        r"Orthophoto: (\d+)/(\d+) tiles, (.+) / (.+)",
        r"オルソフォト：\1/\2 枚、\3 / \4",
    ),
    (
        r"Orthophoto CIR: (\d+)/(\d+) tiles, (.+) / (.+)",
        r"赤外オルソフォト：\1/\2 枚、\3 / \4",
    ),
    (
        ('Geomorphological map \\(whole country, first time only\\): (.+) '
         '/ (.+)'),
        r"地形分類図（全国、初回のみ）：\1 / \2",
    ),
    (r"Geomorphological map: unpacking\.\.\.", r"地形分類図：展開しています…"),
    (r"Combining the area… (\d+)%", r"範囲をまとめています… \1%"),
    (
        r"Combining the area \(repaired polygons\)… (\d+)%",
        r"範囲をまとめています（ポリゴンの形を直して）… \1%",
    ),
    (
        r"Catchments: preparing the (\S+) m grid\.\.\.",
        r"流域範囲：\1 mのグリッドを準備しています…",
    ),
    (
        r"Catchments: routing the flow… (\d+)%",
        r"流域範囲：流れの道筋を決めています… \1%",
    ),
    (
        r"Catchments: accumulating the flow \(MFD\)… (\d+)%",
        r"流域範囲：流れの量を集めています（MFD）… \1%",
    ),
    (
        r"Catchments: finding the streams… (\d+)%",
        r"流域範囲：谷を探しています… \1%",
    ),
    (
        r"Checking VIRTUAL SHIZUOKA tiles\.\.\. (\d+)/(\d+)",
        r"VIRTUAL SHIZUOKAのタイルを確認しています… \1/\2",
    ),
    (
        r"Downloading VIRTUAL SHIZUOKA tiles\.\.\. (\d+)/(\d+)",
        r"VIRTUAL SHIZUOKAのタイルをダウンロードしています… \1/\2",
    ),
    (
        r"Fetching GSI DEM tiles\.\.\. (.*)",
        r"国土地理院DEMを取得しています… \1",
    ),
    (
        r"Fetching Terrarium DEM tiles\.\.\. (.*)",
        r"Terrarium DEMを取得しています… \1",
    ),
    (
        r"Nagano DEM tile (\d+)/(\d+) \((.+?)\): locating\.\.\.",
        r"長野県DEMタイル \1/\2（\3）：場所を確認しています…",
    ),
    (
        r"Nagano DEM tile (\d+)/(\d+) \((.+?)\): checking (.+)\.\.\.",
        r"長野県DEMタイル \1/\2（\3）：\4を確認しています…",
    ),
    (
        r"Nagano DEM tile (\d+)/(\d+) \((.+?)\): downloading (.+) MB\.\.\.",
        r"長野県DEMタイル \1/\2（\3）：ダウンロードしています \4 MB…",
    ),
    (r"Fetching (.+)… (\d+)/(\d+)", r"\1を取得しています… \2/\3"),
    (
        r"The DEM download was cut off; trying again \((\d+)/(\d+)\)…",
        r"DEMのダウンロードが途中で切れました。やり直しています（\1/\2）…",
    ),
    (
        ('DEM transfer: ([\\d.]+) MB / calculating total; (\\d+)/(\\d+) '
         'downloaded, (\\d+) reused, (\\d+) active\\.'),
        r"DEM受信：\1 MB／総量を計算中、取得 \2/\3 枚・再利用 \4 枚・取得中 \5 本",
    ),
    (
        ('DEM transfer: ([\\d.]+) MB / about ([\\d.]+) MB; (\\d+)/(\\d+) '
         'downloaded, (\\d+) reused, (\\d+) active\\.'),
        r"DEM受信：\1／約\2 MB、取得 \3/\4 枚・再利用 \5 枚・取得中 \6 本",
    ),
    (
        ('DEM transfer: ([\\d.]+) MB / ([\\d.]+) MB; (\\d+)/(\\d+) '
         'downloaded, (\\d+) reused, (\\d+) active\\.'),
        r"DEM受信：\1／\2 MB、取得 \3/\4 枚・再利用 \5 枚・取得中 \6 本",
    ),
    (
        r"Checking where (.+) has data…",
        r"\1のデータがある範囲を確認しています…",
    ),
    (r"Reading elevation data… (\d+)%", r"標高データを読み込んでいます… \1%"),
    (
        r"Reading (.+) \((\d+) tile\(s\)\)…",
        r"\1を読み込んでいます（\2タイル）…",
    ),
)


def _japanese_terrain_message(message):
    ('A progress message of the analysis job in Japanese (as is if '
     'unknown).')

    if message in _TERRAIN_MESSAGES_JA:
        return _TERRAIN_MESSAGES_JA[message]
    if message.startswith("DSM: "):
        # The regional analysis's DSM, fetched like the DEM.
        return "DSM：" + _japanese_terrain_message(message[len("DSM: "):])
    for pattern, replacement in _TERRAIN_PATTERNS_JA:
        match = re.fullmatch(pattern, message)
        if match:
            return match.expand(replacement)
    return message


# Why an analysis stopped (English, from the analysis job) in Japanese.
# Messages meant for the developer only stay in English.
_TERRAIN_ERRORS_JA = {
    "The analysis area has no usable geometry.": "解析範囲に使用できる形状がありません。",
    "The analysis area does not have a usable extent.": "解析範囲に使用できる広がりがありません。",
    "The analysis area CRS is not defined.": "解析範囲の座標系が定義されていません。",
    "The analysis area could not be transformed.": "解析範囲の座標を変換できませんでした。",
    "The analysis area is empty.": "解析範囲が空です。",
    "The analysis area does not cover any DEM cells.": "解析範囲にDEMのセルがありません。",
    ('DEM does not contain valid elevations in the analysis area. '
     'A tile or file can hold heights in only part of its area.'): (
         "解析範囲のDEMに有効な標高がありません。タイルやファイルは、"
         "範囲の一部にしか標高が無いことがあります（網目はタイルのある"
         "範囲です）。解析範囲を、データのある所に動かしてください。"
     ),
    ('DEM has no valid elevation values in the '
     'analysis range.'): "解析範囲のDEMに有効な標高がありません。",
    ('No VIRTUAL SHIZUOKA tiles '
     'cover the analysis area.'): "解析範囲にかかるVIRTUAL SHIZUOKAのタイルがありません。",
    ('No VIRTUAL SHIZUOKA tiles '
     'are available for the '
     'analysis area.'): "解析範囲で取得できるVIRTUAL SHIZUOKAのタイルがありません。",
    ('No Nagano Prefecture DEM tiles cover '
     'the analysis area.'): "解析範囲にかかる長野県DEMのタイルがありません。",
    ('No Nagano Prefecture DEM tiles could '
     'be fetched for this area.'): "この範囲の長野県DEMのタイルを取得できませんでした。",
    ('No published Gifu elevation grids cover '
     'the analysis area.'): "解析範囲に岐阜県の公開グリッドがありません。",
    ('No usable Gifu elevation grid could be '
     'fetched for this area.'): "この範囲で使える岐阜県のグリッド標高データを取得できませんでした。",
    ('No elevation data for this area '
     '(outside the source coverage).'): "この範囲の標高データがありません（取得元の提供範囲の外です）。",
    "Could not combine the downloaded tiles.": "ダウンロードしたタイルをまとめられませんでした。",
    "Could not write the elevation GeoTIFF.": "標高のGeoTIFFを書き出せませんでした。",
    remote_dem.LERC_MISSING_MESSAGE: 'このQGISのGDALは、LINZのデータに使われているLERC圧縮の'
                                     'GeoTIFFを読めません。'
    "LERCに対応したGDALのQGISを使ってください。",
    "The local DEM file cannot be opened.": "ローカルDEMファイルを開けません。",
    ('DEM/DSM CRS is unknown. '
     'Assign the correct source '
     'CRS before analysis.'): "DEMの座標系がわかりません。解析の前に正しい座標系を設定してください。",
    ('DEM/DSM CRS is invalid. '
     'Check the source CRS before '
     'analysis.'): "DEMの座標系が正しくありません。解析の前に座標系を確認してください。",
    ('DEM/DSM requires a projected or '
     'geographic horizontal CRS.'): "DEMには投影座標系か地理座標系が必要です。",
    ('Automatic '
     'UTM '
     'conversion '
     'supports '
     '80 S to 84 '
     'N. Supply '
     'a local '
     'metric '
     'projected '
     'DEM.'): "UTMへの自動変換は南緯80°から北緯84°までです。メートル単位の投影座標系のDEMを用意してください。",
    "Clip extent is outside DEM bounds": "解析範囲がDEMの範囲の外です。",
    "Could not determine the analysis DEM grid.": "解析用のDEMのグリッドを決められませんでした。",
    "DEM conversion failed.": "DEMを変換できませんでした。",
    ('DEM conversion produced no valid '
     'elevation values.'): "DEMを変換しましたが、有効な標高の値がありません。",
    'GRASS (r.watershed) is not available in this QGIS. Enable the GRASS '
    'processing '
    "provider to create catchments.": 'このQGISではGRASS（r.watershed）を使えません。流'
                                      '域範囲図を作るには、'
    "GRASSのプロセシングを有効にしてください。",
    "Could not prepare the DEM for catchments.": "流域範囲のためのDEMを準備できませんでした。",
    ('GRASS r.watershed did not produce '
     'catchments.'): "GRASS r.watershedで流域ができませんでした。",
    "The catchments could not be computed.": "流域を計算できませんでした。",
}
_TERRAIN_ERROR_PATTERNS_JA = (
    (
        r"All tile downloads failed\.\n(.*)",
        r"タイルのダウンロードがすべて失敗しました。\n\1",
    ),
    (
        'VIRTUAL SHIZUOKA could not be reached \\(no answer from the '
        'server\\)\\. '
        r"Check the network and run again\.\n(.*)",
        r"VIRTUAL SHIZUOKAにつながりませんでした（サーバーから応答がありません）。"
        r"通信の状態を確かめて、もう一度実行してください。\n\1",
    ),
    (
        r"GSI DEM tiles are unavailable for this area\.",
        r"この範囲の国土地理院DEMを取得できません。",
    ),
    (
        r"Terrarium DEM tiles are unavailable for this area\.",
        r"この範囲のTerrarium DEMを取得できません。",
    ),
    (
        r"The service returned an error instead of elevation data: (.*)",
        r"取得元のサービスが標高データの代わりにエラーを返しました：\1",
    ),
    (
        r"Unsupported elevation unit: (.+)\. Supply elevations in metres\.",
        r"標高の単位（\1）に対応していません。メートル単位の標高を用意してください。",
    ),
    (
        r"The download was cut off.*",
        r"ダウンロードが途中で切れました。"
        r"通信の状態を確かめて、もう一度実行してください。",
    ),
    (
        r"A DEM tile kept in the QLAE folder is damaged: ([^\n]+)\n.*",
        r"QLAEフォルダに保存したDEMのタイルが壊れています：\1\n"
        r"QLAEフォルダではなく元の取得元を選んで、もう一度実行してください。"
        r"タイルを取り直して置き換えます。",
    ),
    (r"File not found: (.+)", r"ファイルが見つかりません：\1"),
    (r"Cannot open DEM: (.+)", r"DEMを開けません：\1"),
)


def _terrain_error_text(error):
    """Why an analysis stopped, in the plugin's language (as is if unknown)."""

    if error == "package_exists":
        # Normally caught before running; the job's own check, worded.
        return _name_taken_text()
    if error.startswith(DISK_FULL_ERROR + "\n"):
        return _disk_full_text(error)
    if error == NO_KEPT_TILES_ERROR:
        return tr(
            'The QLAE folder holds no tiles of this data over the '
            'analysis area. '
            "The mesh on the preview shows where it has them.",
            "QLAEフォルダに、解析範囲にかかるこのデータのタイルがありません。"
            "プレビューの網目が、タイルのある範囲です。",
        )
    if error == NAGANO_SERVICE_ERROR:
        return tr(
            "The Nagano DEM service (G-Spatial Information Center) refused "
            "or did not answer. It may limit repeated access for a while. "
            "Try again later; kept tiles in the QLAE folder can still be "
            "used.",
            "長野県DEMの配信元（G空間情報センター）から拒否されたか、応答が"
            "ありませんでした。続けてアクセスすると、しばらく止められることが"
            "あります。時間をおいてやり直してください。QLAEフォルダの保存済み"
            "タイルは使えます。",
        )
    if not is_japanese():
        return error
    if error in _TERRAIN_ERRORS_JA:
        return _TERRAIN_ERRORS_JA[error]
    for pattern, replacement in _TERRAIN_ERROR_PATTERNS_JA:
        match = re.fullmatch(pattern, error, re.DOTALL)
        if match:
            return match.expand(replacement)
    return error


def _tile_reuse_text(manifest):
    """A line (with a leading newline) on the source tiles kept from earlier
    analyses and used again, or "" when the source keeps none."""

    source = (manifest or {}).get("source") or {}
    reused = source.get("tiles_reused")
    downloaded = source.get("tiles_downloaded")
    if reused is None or downloaded is None:
        return ""
    if source.get("from_qlae_folder"):
        return "\n" + tr(
            "DEM tiles: {} from the QLAE folder.",
            "DEMのタイル：QLAEフォルダから {} 枚。",
        ).format(reused)
    if source.get("tile_store") == "folder":
        where = tr("the chosen folder", "保存場所")
    else:
        where = tr("kept while QGIS runs", "QGISの起動中の一時保存")
    return "\n" + tr(
        "DEM tiles: {} reused, {} downloaded ({}).",
        "DEMのタイル：再利用 {} 枚、取得 {} 枚（{}）。",
    ).format(reused, downloaded, where)


def _disk_full_text(error):
    """The analysis stopped because a disk ran out of space (the error is
    DISK_FULL_ERROR, then the folder, its free and its whole bytes)."""

    lines = error.split("\n")
    folder = lines[1] if len(lines) > 1 else ""
    try:
        free_gb, total_gb = float(lines[2]) / 1e9, float(lines[3]) / 1e9
    except (IndexError, ValueError):
        free_gb = total_gb = None
    text = tr(
        "The disk ran out of space in {}",
        "{} のディスクの空きが足りなくなりました",
    ).format(folder)
    if total_gb is not None:
        text += tr(
            " (free {} GB of {} GB)",
            "（空き {} GB／全体 {} GB）",
        ).format(_format_gb(free_gb), _format_gb(total_gb))
    text += (
        tr(".", "。")
        + "\n"
        + tr(
            "Make the area smaller, or free some space there.",
            "範囲を狭くするか、そこの空きを増やしてください。",
        )
    )
    if (
        os.path.exists("/.flatpak-info")
        and folder == tempfile.gettempdir()
        and total_gb
    ):
        text += "\n" + tr(
            "In the Flatpak QGIS, this temporary folder is held in memory and "
            "holds about {} GB at most.",
            "Flatpak版のQGISでは、この一時フォルダーはメモリ上にあり、"
            "約{} GBまでしか使えません。",
        ).format(_format_gb(total_gb))
    return text


def _regional_text(manifest):
    """A line (with a leading newline) on the regional analysis, or ""."""

    regional = (manifest or {}).get("regional") or {}
    if not regional:
        return ""
    name = tr(*regional.get("name", ("Regional analysis", "地域の解析")))
    if regional.get("error"):
        return "\n" + tr(
            "{} could not be made (see the QGIS log).",
            "{}は作成できませんでした（QGISのログを参照）。",
        ).format(name)
    text = "\n" + tr(
        "{} was added (Regional, in analysis management).",
        "{}を追加しました（解析管理の「地域」）。",
    ).format(name)
    names = {
        "orthophoto": tr("the orthophoto", "オルソフォト"),
        "cir": tr("the CIR orthophoto", "赤外オルソフォト"),
        "dsm": tr("the DSM (object height)", "DSM（地物の高さ）"),
        "canopy": tr(
            "the object height (trees and buildings)",
            "地物の高さ（樹木・建物）",
        ),
        "filled_dem": tr("the DEM with its holes filled", "DEM（穴埋め）"),
        "gmm": tr("the geomorphological map", "地形分類図"),
        "prefetch": tr("the regional data", "地域のデータ"),
        "cs_valley": tr("the CS Valley", "CS Valley"),
        "valley_flow": tr("the valley flow", "沢の成立"),
        "tree_species": tr("the tree species (DLR)", "樹種（DLR）"),
        "france_forest": tr(
            "the forest data (IGN, ONF)", "森林のデータ（IGN・ONF）"
        ),
        "forest_functions": tr(
            "the forest function map (Bavaria)", "森林の働きの図（バイエルン）"
        ),
        "forest_mesh": tr(
            "the national forest resource mesh (Forestry Agency)",
            "全国森林資源メッシュ（林野庁）",
        ),
    }
    for key, error in (regional.get("errors") or {}).items():
        text += "\n" + tr(
            "{} could not be made: {}", "{}は作成できませんでした：{}"
        ).format(names.get(key, key), error)
    return text


def _geopdf_dem_missing_text(manifest):
    """A line (with a leading newline) when the DEM for the GeoPDF was not
    made (analyses/terrain.py: geopdf_dem_missing), or ""."""

    reason = (manifest or {}).get("geopdf_dem_missing")
    if not reason:
        return ""
    because = {
        "network": tr(
            "the network could not be reached",
            "ネットワークに接続できないため",
        ),
        "too_wide": tr(
            "its gaps could not be filled (the area is too wide)",
            "補完できないため（範囲が広すぎます）",
        ),
    }.get(
        reason,
        tr(
            "of an error (see the QGIS log)",
            "エラーのため（QGISのログを参照）",
        ),
    )
    return "\n" + tr(
        "{} was not made because {}.",
        "{}は{}作成できませんでした。",
    ).format(result_writer.GEOPDF_DEM_NAME, because)


def _coverage_gap_text(manifest):
    """A line (with a leading newline) when the DEM left part of the area
    blank (outside the source's coverage, such as across a state border),
    or ""."""

    grid = (manifest or {}).get("analysis_grid") or {}
    covered = grid.get("valid_coverage_percent")
    if covered is None or covered >= 99.9:
        return ""
    missing = 100.0 - covered
    share = (
        tr("under 1%", "1%未満")
        if missing < 1.0
        else "{:.0f}%".format(missing)
    )
    return "\n" + tr(
        "Part of the analysis area ({}) has no data from this source; "
        "that part is blank.",
        "解析範囲の一部（{}）に、この取得元のデータがありませんでした。"
        "その部分は空白です。",
    ).format(share)


def _grass_fallback_text(manifest):
    ('A line (with a leading newline) when numpy took over from GRASS, or '
     '"".')

    info = (manifest or {}).get("watershed") or {}
    if not info.get("grass_error"):
        return ""
    return "\n" + tr(
        "Catchments: GRASS could not run, so they were computed in the plugin "
        "(the reason is in the QGIS log).",
        "流域範囲：GRASSを実行できなかったため、プラグイン内の計算で作りました"
        "（理由はQGISのログにあります）。",
    )


# Analyses still running when their window was closed: held here until their
# thread ends (see cleanup()).
_RUNNING_WORKERS = set()


def _memory_risk_text():
    """What may happen when memory runs out, for this OS."""
    if sys.platform.startswith("linux"):
        return tr(
            "If memory runs out, the system closes QGIS without a message, "
            "and unsaved work is lost.",
            "メモリが足りなくなると、システムがQGISを何も表示せずに終了させ、"
            "保存していない作業は失われます。",
        )
    return tr(
        "If memory runs out, the PC may become very slow, or QGIS may stop "
        "with an error or close.",
        "メモリが足りなくなると、PCが極端に遅くなるか、QGISがエラーで止まる・"
        "終了するおそれがあります。",
    )


_WATERSHED_STATUS_TEXTS = (
    'To get catchments right, a wider area is fetched and the catchments '
    'are computed on it,\n'
    'then cut to the needed area. The DEM is read wider than the area '
    'you chose.',
    "流域を正確に出すために、範囲を広く取得して流域を計算し、その後必要な範囲で切り取ります。\n"
    "ユーザーが指定した範囲より広くDEMを読み込みます。",
)


def _watershed_status_text():
    return tr(*_WATERSHED_STATUS_TEXTS)


# Size notice before an analysis. The thresholds are areas of a 0.5 m DEM
# (the finest sources); other sources are compared by the number of cells,
# so a coarser DEM can cover a wider area before the notice.
DEM_NOTICE_KM2 = 40.0
DEM_STRONG_NOTICE_KM2 = 100.0
DEM_NOTICE_REFERENCE_CELL_M = 0.5
# The DEM is read as float64 (terrain/dem_loader.py).
DEM_BYTES_PER_CELL = 8

# Cell size (m) of the sources with a fixed grid.
_DEM_SOURCE_CELL_M = {
    "vs_lp": 0.5,
    "nagano_sabo": 0.5,
    "nagano_rinmu": 0.5,
    "gifu_grid": 0.5,
    "ahn_dtm": 0.5,
    "ign_mnt": 0.5,
    "linz_dem": 1.0,
    "rlp_dgm1": 1.0,
    "by_dgm1": 1.0,
}
# Tile sources: zoom level of the 256-pixel tiles (terrain/dem_loader.py).
# "GSI best" takes 1 m tiles where they exist, so it is counted as 1 m.
_DEM_TILE_ZOOM = {
    "gsi:best": 17,
    "gsi:1m": 17,
    "gsi:5m": 15,
    "gsi:10m": 14,
    "terrarium:2m": 14,
    "terrarium:5m": 13,
    "terrarium:10m": 12,
}
_EARTH_CIRCUMFERENCE_M = 40075016.686


def _dem_size_estimate(specification):
    """(area in km², DEM cells) of the area an analysis reads, or None.

    The area is the one analyses/terrain.py fetches: the A-series frame of
    the analysis area, widened for catchments.
    """

    crs = QgsCoordinateReferenceSystem.fromWkt(
        specification.get("aoi_crs_wkt") or ""
    )
    values = specification.get("aoi_bbox")
    if values and len(values) == 4:
        box = QgsRectangle(*values)
    else:
        geometry = QgsGeometry.fromWkt(specification.get("aoi_wkt") or "")
        box = (
            None
            if geometry.isNull() or geometry.isEmpty()
            else geometry.boundingBox()
        )
    if not crs.isValid() or box is None or box.isEmpty():
        return None
    try:
        xmin, xmax, ymin, ymax = _a_series_envelope(
            (box.xMinimum(), box.xMaximum(), box.yMinimum(), box.yMaximum()),
            bool(specification.get("preview_landscape", False)),
        )
    except Exception:  # an unusable extent: the analysis itself reports it
        return None
    if "watershed" in specification.get("outputs", ()):
        half_w = (xmax - xmin) * WATERSHED_WIDEN / 2.0
        half_h = (ymax - ymin) * WATERSHED_WIDEN / 2.0
        cx = (xmin + xmax) / 2.0
        cy = (ymin + ymax) / 2.0
        xmin, xmax, ymin, ymax = (
            cx - half_w,
            cx + half_w,
            cy - half_h,
            cy + half_h,
        )
    frame = QgsGeometry.fromRect(QgsRectangle(xmin, ymin, xmax, ymax))

    project = QgsProject.instance()
    measure = QgsDistanceArea()
    measure.setSourceCrs(crs, project.transformContext())
    if not measure.setEllipsoid(crs.ellipsoidAcronym() or "EPSG:7030"):
        measure.setEllipsoid("EPSG:7030")
    try:
        area_m2 = measure.measureArea(frame)
        center = QgsCoordinateTransform(
            crs, QgsCoordinateReferenceSystem("EPSG:4326"), project
        ).transform(frame.centroid().asPoint())
    except QgsCsException:
        return None
    cell_m2 = _dem_cell_area_m2(specification, center.y())
    if not area_m2 or not cell_m2 or not math.isfinite(area_m2):
        return None
    return area_m2 / 1e6, area_m2 / cell_m2


def _dem_cell_area_m2(specification, latitude):
    """Ground area (m²) of one DEM cell for the chosen source, or None."""

    key = specification.get("source_key") or ""
    if key in _DEM_SOURCE_CELL_M:
        return _DEM_SOURCE_CELL_M[key] ** 2
    cos_lat = math.cos(math.radians(latitude))
    if key in _DEM_TILE_ZOOM:
        # Web Mercator pixels shrink on the ground by cos(latitude).
        side = (
            _EARTH_CIRCUMFERENCE_M / (256 * 2 ** _DEM_TILE_ZOOM[key]) * cos_lat
        )
        return side * side
    if specification.get("source_kind") != "local":
        return None
    from osgeo import gdal

    dataset = gdal.Open(specification.get("source_path") or "")
    if dataset is None:
        return None
    gt = dataset.GetGeoTransform(can_return_null=True)
    source_crs = QgsCoordinateReferenceSystem.fromWkt(
        dataset.GetProjection() or ""
    )
    dataset = None
    if not gt:
        return None
    width, height = abs(gt[1]), abs(gt[5])
    if source_crs.isGeographic():
        width *= 111320.0 * cos_lat
        height *= 110574.0
    elif source_crs.isValid():
        factor = QgsUnitTypes.fromUnitToUnitFactor(
            source_crs.mapUnits(), Qgis.DistanceUnit.Meters
        )
        width *= factor
        height *= factor
    return width * height


def _format_gb(size_gb):
    if size_gb < 1.0:
        return "{:.2f}".format(size_gb)
    if size_gb < 10.0:
        return "{:.1f}".format(size_gb)
    return "{:,.0f}".format(size_gb)


def _load_packaged_style(layer, package_path, member):
    """Apply a QML stored in the analysis ZIP."""

    import zipfile

    try:
        with zipfile.ZipFile(package_path) as archive:
            qml = archive.read(member).decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile):
        return
    document = QDomDocument()
    result = document.setContent(qml)
    # PyQt5 returns (ok, message, line, column); PyQt6 may return a result
    # object.
    ok = result[0] if isinstance(result, tuple) else bool(result)
    if ok:
        layer.importNamedStyle(document)
        _labels_in_language(layer)


_JAPANESE_TEXT = re.compile("[぀-ヿ㐀-鿿＀-￯]")


# The catchment style's labels (terrain/styles.py), in English only in the
# analysis ZIPs: their Japanese.
_CATCHMENT_LABELS_JA = {
    "whole": "完全な流域",
    "cut by the DEM edge": "不完全な流域（DEMの端）",
}


def _label_in_language(label):
    """One side of a two-language legend label ("スギ / Sugi", "Erholung 1 /
    休養1"): the side with Japanese in Japanese, the other in English. Other
    labels are kept as they are."""
    if label in _CATCHMENT_LABELS_JA:
        return tr(label, _CATCHMENT_LABELS_JA[label])
    parts = (label or "").split(" / ")
    if len(parts) != 2:
        return label
    japanese = [bool(_JAPANESE_TEXT.search(part)) for part in parts]
    if japanese[0] == japanese[1]:
        return label
    return parts[japanese.index(is_japanese())].strip()


def _labels_in_language(layer):
    """The legend labels of a vector layer's style in the window's language
    (the styles of the regional analyses keep both, see
    _label_in_language), as the layer names are chosen when loaded."""
    from qgis.core import (
        QgsCategorizedSymbolRenderer,
        QgsGraduatedSymbolRenderer,
        QgsRuleBasedRenderer,
    )

    if layer.type() != Qgis.LayerType.Vector:
        return
    renderer = layer.renderer()
    if isinstance(renderer, QgsRuleBasedRenderer):
        rules = list(renderer.rootRule().children())
        while rules:
            rule = rules.pop()
            rule.setLabel(_label_in_language(rule.label()))
            rules.extend(rule.children())
    elif isinstance(renderer, QgsCategorizedSymbolRenderer):
        for index, category in enumerate(renderer.categories()):
            renderer.updateCategoryLabel(
                index, _label_in_language(category.label())
            )
    elif isinstance(renderer, QgsGraduatedSymbolRenderer):
        for index, item in enumerate(renderer.ranges()):
            renderer.updateRangeLabel(
                index, _label_in_language(item.label())
            )


def _extent_area_m2(extent, crs):
    """Area of a map extent on the ellipsoid (m²), or None. Right in a
    geographic CRS too."""
    if extent is None or extent.isEmpty() or not crs.isValid():
        return None
    measure = QgsDistanceArea()
    measure.setSourceCrs(crs, QgsProject.instance().transformContext())
    if not measure.setEllipsoid(crs.ellipsoidAcronym() or "EPSG:7030"):
        measure.setEllipsoid("EPSG:7030")
    try:
        area = measure.measureArea(QgsGeometry.fromRect(extent))
    except QgsCsException:
        return None
    return area if area and math.isfinite(area) and area > 0 else None


def _area_text(area_m2):
    """An area in hectares, km² from 10,000 ha up."""
    hectares = area_m2 / 1e4
    if hectares >= 10000:
        return "{:,.0f} km²".format(area_m2 / 1e6)
    if hectares >= 100:
        return "{:,.0f} ha".format(hectares)
    if hectares >= 10:
        return "{:.1f} ha".format(hectares)
    return "{:.2f} ha".format(hectares)


def _dem_source_note(key):
    """Short note under the DEM source, from the country files (terrain/
    sources/): at most three lines, each fitting the width beside the
    labels without wrapping."""

    lines = sources.get(key).get("note") or ()
    return "\n".join(tr(*line) for line in lines)


_PREVIEW_NAVIGATION_EVENTS = (
    QEvent.Type.Wheel,
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease,
    QEvent.Type.MouseButtonDblClick,
    QEvent.Type.MouseMove,
    QEvent.Type.KeyPress,
    QEvent.Type.KeyRelease,
)


def _package_layers(package_path):
    """Session layers that belong to one analysis package."""

    absolute = os.path.abspath(package_path)
    return [
        layer
        for layer in QgsProject.instance().mapLayers().values()
        if layer.customProperty("qlae/package_path", "") == absolute
        and _is_session_analysis_layer(layer)
    ]


def _package_layer_group(package_path):
    """The analysis group in the QGIS layer panel that holds the package."""

    root = QgsProject.instance().layerTreeRoot()
    for layer in _package_layers(package_path):
        node = root.findLayer(layer.id())
        if node is None:
            continue
        # Layers sit in <plugin group>/<analysis>/<sub groups...>.
        group = node.parent()
        while (
            group is not None
            and group.parent() is not None
            and not (
                isinstance(group.parent(), QgsLayerTreeGroup)
                and group.parent().name() == PLUGIN_NAME
            )
        ):
            group = group.parent()
        # Never fall back to the whole layer tree (layers moved by the user).
        if isinstance(group, QgsLayerTreeGroup) and group.parent() is not None:
            return group
    return None


def _analysis_summary(manifest, package_path, include_name=True):
    grid = manifest.get("analysis_grid", {})
    source = manifest.get("source", {})
    source_name = source.get("dataset") or source.get("name", "")
    lines = []
    if include_name:
        lines.append(
            tr("Name: {}", "解析名：{}").format(
                manifest.get("analysis_name", "")
            )
        )
    lines.append(tr("DEM: {}", "DEM：{}").format(source_name))
    if grid:
        lines.append(
            tr(
                "Grid: {:.3f} m / {} × {}", "グリッド：{:.3f} m / {} × {}"
            ).format(
                grid.get("cell_size_m", 0.0),
                grid.get("columns", 0),
                grid.get("rows", 0),
            )
        )
        lines.append(
            tr("Valid coverage: {:.3f}%", "有効範囲：{:.3f}%").format(
                grid.get("valid_coverage_percent", 0.0)
            )
        )
    lines.append(tr("Package: {}", "ZIP：{}").format(package_path))
    return "\n".join(lines)


def _repaint_canvas_without_cache(canvas):
    """Redraw a map canvas from scratch, dropping cached layer images."""

    try:
        canvas.stopRendering()
        clear_cache = getattr(canvas, "clearCache", None)
        if clear_cache is not None:
            clear_cache()
        canvas.refresh()
    except RuntimeError:
        # The canvas was deleted (QGIS is closing).
        pass


_PROJECT_SCOPE = "qlae"
_PREVIEW_OVERLAY_KEY = "preview/overlay_layer_id"
_PREVIEW_BASE_MAP_KEY = "preview/base_map_layer_id"
_AREA_POLYGON_KEY = "area/polygon_layer_id"
_PREVIEW_ORIENTATION_KEY = "preview/orientation"
_PAPER_KEY = "preview/paper"
_EXPORT_DPI_KEY = "export/dpi"
_GEOPDF_DPI_KEY = "export/geopdf_dpi"
_OPTIONAL_LAYER_1_KEY = "management/optional_layer_1_id"
_OPTIONAL_LAYER_2_KEY = "management/optional_layer_2_id"
# On/off of the layer of each on/off button (stored only when clicked).
_OVERLAY_ON_KEY = "preview/overlay_on"
_BASE_MAP_ON_KEY = "preview/base_map_on"
_OPTIONAL_LAYER_1_ON_KEY = "management/optional_layer_1_on"
_OPTIONAL_LAYER_2_ON_KEY = "management/optional_layer_2_on"


def _stored_preview_layer_id(key):
    """Return the stored layer ID, "" for a stored empty choice, or None."""

    value, ok = QgsProject.instance().readEntry(_PROJECT_SCOPE, key, "")
    return value if ok else None


def _stored_preview_layer(key, candidates):
    """Return (usable, layer) for a preview choice saved in the project."""

    layer_id = _stored_preview_layer_id(key)
    if layer_id is None:
        return False, None
    if not layer_id:
        return True, None
    layer = QgsProject.instance().mapLayer(layer_id)
    if layer is not None and layer in candidates:
        return True, layer
    return False, None


def _is_network_layer(layer):
    """WMS/WMTS/XYZ/WCS/ArcGIS services or URL-backed layers."""

    if layer.providerType().lower() in (
        "wms",
        "wcs",
        "wfs",
        "arcgismapserver",
        "arcgisfeatureserver",
        "vectortile",
    ):
        return True
    source = layer.source().lower()
    return (
        source.startswith(("http://", "https://", "/vsicurl/"))
        or "url=http" in source
    )


def _is_base_preview_layer(layer):
    """Network-derived layers and all raster layers belong to the lower row."""

    return _is_network_layer(layer) or layer.type() == Qgis.LayerType.Raster


def _plugin_version():
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(
        os.path.join(os.path.dirname(__file__), "metadata.txt"),
        encoding="utf-8",
    )
    return parser.get("general", "version", fallback="development")


def _top_level_output_group(root):
    """Return the QLAE group and keep it at the top of the layer panel."""

    plugin_group = next(
        (
            child
            for child in root.children()
            if isinstance(child, QgsLayerTreeGroup)
            and child.name() == PLUGIN_NAME
        ),
        None,
    )
    if plugin_group is None:
        return root.insertGroup(0, PLUGIN_NAME)
    if root.children() and root.children()[0] is plugin_group:
        return plugin_group

    moved_group = plugin_group.clone()
    root.insertChildNode(0, moved_group)
    root.removeChildNode(plugin_group)
    return moved_group


def _is_session_analysis_layer(layer):
    return session.is_session_layer(layer)


def _prune_empty_output_groups(root):
    plugin_group = next(
        (
            child
            for child in root.children()
            if isinstance(child, QgsLayerTreeGroup)
            and child.name() == PLUGIN_NAME
        ),
        None,
    )
    if plugin_group is None:
        return

    def prune(group):
        for child in list(group.children()):
            if isinstance(child, QgsLayerTreeGroup):
                prune(child)
                if not child.children():
                    group.removeChildNode(child)

    prune(plugin_group)
    if not plugin_group.children():
        root.removeChildNode(plugin_group)


def _style_hillshade(layer):
    renderer = QgsSingleBandGrayRenderer(layer.dataProvider(), 1)
    layer.setRenderer(renderer)
    layer.setOpacity(0.60)
    # Scoped enum: works in PyQt5 (QGIS 3) and is required by PyQt6 (QGIS 4).
    layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
    layer.triggerRepaint()


def _style_morizon_slope(layer):
    values = (20.0, 25.0, 30.0, 35.0, 40.0, 45.0, float("inf"))
    labels = (
        "<= 20",
        "20 - 25",
        "25 - 30",
        "30 - 35",
        "35 - 40",
        "40 - 45",
        "> 45",
    )
    items = [
        QgsColorRampShader.ColorRampItem(value, QColor(color), label)
        for value, color, label in zip(values, SLOPE_COLORS, labels)
    ]
    color_shader = QgsColorRampShader(0.0, 90.0)
    discrete = getattr(QgsColorRampShader, "Discrete", None)
    if discrete is None:
        discrete = QgsColorRampShader.Type.Discrete
    color_shader.setColorRampType(discrete)
    color_shader.setColorRampItemList(items)
    raster_shader = QgsRasterShader()
    raster_shader.setRasterShaderFunction(color_shader)
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(), 1, raster_shader
    )
    layer.setRenderer(renderer)
    layer.setOpacity(0.65)
    layer.triggerRepaint()
