# -*- coding: utf-8 -*-
"""The mesh over an area on the preview (a local DEM, the QLAE folder's
tiles, a network source's coverage): a thin outline and diagonal lines.

The lines are made here and cut to the area, not drawn with a pattern fill:
a pattern fill on a rubber band drew the holes of an area (France's gaps)
filled, twice over. Only the part in view is made, so it stays light; it is
made again shortly after the view changes, keeping the spacing in pixels.
"""

import math

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsLineSymbol,
    QgsPointXY,
    QgsProject,
    QgsSimpleLineSymbolLayer,
)
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor

# Lines this far apart and this wide, in screen pixels. The outlines are
# black on a white casing, so they read on aerial photos and on hillshades
# alike (blue was lost on both); the hatch stays a light blue.
SPACING_PX = 16
LINE_PX = 0.6
OUTLINE_PX = 1.2
OUTLINE_CASING_PX = 4.4
COLOR_LINES = QColor(30, 90, 200, 150)
COLOR_OUTLINE = QColor(0, 0, 0, 230)
COLOR_OUTLINE_CASING = QColor(255, 255, 255, 235)
# The outline of a source's region: dashed, apart from the mesh's outline.
COLOR_REGION = QColor(0, 0, 0, 230)
COLOR_REGION_CASING = QColor(255, 255, 255, 235)
REGION_PX = 1.4
REGION_CASING_PX = 3.6


def _line_symbol(color, width, casing=None, casing_width=0.0, dashed=False):
    """A line, optionally on a wider solid casing (a halo)."""
    layers = []
    if casing is not None:
        under = QgsSimpleLineSymbolLayer(casing, casing_width)
        under.setWidthUnit(Qgis.RenderUnit.Pixels)
        layers.append(under)
    layer = QgsSimpleLineSymbolLayer(color, width)
    layer.setWidthUnit(Qgis.RenderUnit.Pixels)
    if dashed:
        layer.setPenStyle(Qt.PenStyle.DashLine)
    layers.append(layer)
    return QgsLineSymbol(layers)


def region_outline(canvas):
    """A rubber band for a source's region: a black dashed line on white."""
    band = QgsRubberBand(canvas, Qgis.GeometryType.Line)
    band.setSymbol(_line_symbol(
        COLOR_REGION, REGION_PX, COLOR_REGION_CASING, REGION_CASING_PX,
        dashed=True,
    ))
    return band


def _linework(geometry):
    """Keep line parts of a hatch intersection; boundary touches add points."""

    paths = [
        part.asPolyline()
        for part in geometry.asGeometryCollection()
        if part.type() == Qgis.GeometryType.Line and not part.isEmpty()
    ]
    return QgsGeometry.fromMultiPolylineXY(
        [path for path in paths if len(path) >= 2]
    )


class MeshOverlay:
    """Rubber bands, so the mesh is drawn over every layer of the preview
    (its edge stays visible over a hillshade or CS map overlay)."""

    def __init__(self, canvas):
        self._canvas = canvas
        self._lines = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._lines.setSymbol(_line_symbol(COLOR_LINES, LINE_PX))
        self._outline = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._outline.setSymbol(_line_symbol(
            COLOR_OUTLINE, OUTLINE_PX, COLOR_OUTLINE_CASING, OUTLINE_CASING_PX
        ))
        self._geometry = None
        self._crs = None
        self._timer = QTimer(canvas)
        self._timer.setSingleShot(True)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self.redraw)
        canvas.extentsChanged.connect(self._timer.start)

    # The rubber band's names, so the window uses it as before.

    def reset(self, *args):
        del args
        self._geometry = None
        self._crs = None
        self._clear()

    def setToGeometry(self, geometry, crs):  # noqa: N802 - as QgsRubberBand
        self._geometry = QgsGeometry(geometry)
        self._crs = crs
        self.redraw()

    def asGeometry(self):  # noqa: N802 - as QgsRubberBand
        return (
            QgsGeometry(self._geometry)
            if self._geometry is not None
            else QgsGeometry()
        )

    def _clear(self):
        self._lines.reset(Qgis.GeometryType.Line)
        self._outline.reset(Qgis.GeometryType.Line)

    def redraw(self):
        self._clear()
        if self._geometry is None or self._geometry.isEmpty():
            return
        canvas_crs = self._canvas.mapSettings().destinationCrs()
        area = QgsGeometry(self._geometry)
        try:
            if (
                self._crs is not None
                and self._crs.isValid()
                and self._crs != canvas_crs
            ):
                area.transform(
                    QgsCoordinateTransform(
                        self._crs,
                        canvas_crs,
                        QgsProject.instance().transformContext(),
                    )
                )
        except QgsCsException:
            return
        extent = self._canvas.extent()
        unit = self._canvas.mapUnitsPerPixel()
        if extent.isEmpty() or unit <= 0:
            return
        # The part in view, with a margin so its edge is not drawn as outline.
        view = extent.buffered(unit * SPACING_PX * 2)
        area = area.clipped(view)
        if area.isEmpty():
            return
        # Detail finer than a pixel is not seen: dropping it keeps the
        # intersection light for intricate areas (France's coverage). A
        # simplified polygon can turn invalid; then the area as it is.
        hatch = self._hatch(view, unit * SPACING_PX)
        simple = area.simplify(unit)
        lines = None
        if simple is not None and not simple.isEmpty():
            lines = _linework(hatch.intersection(simple))
            if not lines.isEmpty():
                area = simple
        if lines is None or lines.isEmpty():
            lines = _linework(hatch.intersection(area))
        self._outline.setToGeometry(QgsGeometry(area.constGet().boundary()))
        self._lines.setToGeometry(lines)

    @staticmethod
    def _hatch(box, step):
        """Lines at 45° and 135° across ``box``, ``step`` map units apart
        (measured across the lines), on a fixed grid so they do not slide
        as the view pans."""
        offset_step = step * math.sqrt(2.0)
        lines = []
        # 45°: y = x + c; 135°: y = -x + c.
        for sign in (1.0, -1.0):
            corners = [
                box.yMinimum() - sign * box.xMinimum(),
                box.yMaximum() - sign * box.xMinimum(),
                box.yMinimum() - sign * box.xMaximum(),
                box.yMaximum() - sign * box.xMaximum(),
            ]
            first = math.floor(min(corners) / offset_step)
            last = math.ceil(max(corners) / offset_step)
            for index in range(first, last + 1):
                c = index * offset_step
                lines.append(
                    [
                        QgsPointXY(box.xMinimum(), sign * box.xMinimum() + c),
                        QgsPointXY(box.xMaximum(), sign * box.xMaximum() + c),
                    ]
                )
        return QgsGeometry.fromMultiPolylineXY(lines)
