# -*- coding: utf-8 -*-
"""Bavaria's forest function map (Waldfunktionskarte, Bayerische
Forstverwaltung) for Germany's regional analysis, with the Bavaria DGM1.

The polygons of each forest function over the analysis frame, from the
state forest administration's map service (ArcGIS REST query, GeoJSON, in
ETRS89 / UTM 32N), as published: whole polygons, not cut or merged.

Licence: the state's pages give CC BY-SA 4.0, a metadata record CC BY 4.0;
the stricter (CC BY-SA 4.0) is followed and named in the credit, with the
cutting to the area.

The default style is the publisher's (the service's drawing info, as of
2026-12): each function's hatching and colours. It is an ordinary QGIS
style: the user may change it; the legend PDF shows this default.
"""

import json
import os

SERVICE = (
    "https://fov-web.bayern.de/server/rest/services/fov/"
    "waldfunktionskarte/MapServer"
)
EPSG = 25832
PAGE = 1000
_USER_AGENT = "Quick Landscape Analysis Explorer (QGIS plugin)"

# (service layer id, key, (English, Japanese, German) name, style): style
# is (hatching, colour, outline colour, outline width pt) or for the
# recreation forest {code: (label, hatching, colour, outline colour)}.
# Hatching as the publisher's (Esri): "solid", "horizontal", "vertical",
# "backward" (\), "forward" (/).
FUNCTIONS = (
    (4, "soil", ("Soil protection forest", "土壌保護林", "Bodenschutzwald"),
     ("backward", "#895a44", "#895a44", 0.6)),
    (5, "recreation", ("Recreation forest", "休養林", "Erholungswald"),
     {21: ("Erholung 1 / 休養1", "horizontal", "#38a800", "#267300"),
      22: ("Erholung 2 / 休養2", "horizontal", "#73dfff", "#70a800")}),
    (6, "avalanche", ("Avalanche protection forest", "雪崩防止林",
                      "Lawinenschutzwald"),
     ("horizontal", "#e600a9", "#ff73df", 0.8)),
    (7, "habitat", (
        "Protection forest for habitat, landscape, genetic resources and "
        "historic stands",
        "生息地・景観・遺伝資源・歴史的林分の保護林",
        "Schutzwald für Lebensraum, Landschaftsbild, Genressourcen und "
        "historisch wertvollen Waldbestand",
    ), ("vertical", "#4ce600", "#38a800", 0.6)),
    (8, "local_climate", (
        "Protection forest for immissions, noise and local climate",
        "大気汚染・騒音・局地気候の保護林",
        "Schutzwald für Immissionen, Lärm und lokales Klima",
    ), ("backward", "#ff00c5", "#ff00c5", 0.6)),
    (9, "regional_climate", ("Regional climate protection forest",
                             "地域の気候保護林",
                             "Regionaler Klimaschutzwald"),
     ("solid", "#ff00c5", "#ff00c5", 0.6)),
    (10, "screen", ("Screening forest", "目隠しの林", "Sichtschutzwald"),
     ("vertical", "#ff73df", "#ff00c5", 0.6)),
)
# A filled function (the publisher fills it) is drawn half through and
# multiplied, so the terrain under it stays readable.
FILL_OPACITY = 0.5
ANGLES = {"horizontal": 0.0, "vertical": 90.0, "backward": 135.0,
          "forward": 45.0}
HATCH_SPACING_MM = 2.0
PT_MM = 0.3528

CREDIT = (
    "Waldfunktionskarte © Bayerische Forstverwaltung, CC BY-SA 4.0 "
    "(https://creativecommons.org/licenses/by-sa/4.0/), cut to the area",
    "Waldfunktionskarte © Bayerische Forstverwaltung、CC BY-SA 4.0"
    "（https://creativecommons.org/licenses/by-sa/4.0/）、範囲で切り出し",
)


def _frame(gt, width, height, wkt, epsg=EPSG):
    """The analysis frame in ``epsg`` (EPSG:25832 by default): (xmin,
    ymin, xmax, ymax)."""
    from osgeo import osr

    source = osr.SpatialReference()
    source.ImportFromWkt(wkt)
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target = osr.SpatialReference()
    target.ImportFromEPSG(epsg)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(source, target)
    xs, ys = [], []
    for i in range(11):
        for x, y in (
            (gt[0] + gt[1] * width * i / 10.0, gt[3]),
            (gt[0] + gt[1] * width * i / 10.0, gt[3] + gt[5] * height),
            (gt[0], gt[3] + gt[5] * height * i / 10.0),
            (gt[0] + gt[1] * width, gt[3] + gt[5] * height * i / 10.0),
        ):
            px, py, _z = transform.TransformPoint(x, y)
            xs.append(px)
            ys.append(py)
    return min(xs), min(ys), max(xs), max(ys)


def _query(layer_id, frame, check=None):
    """The features of one service layer over the frame (GeoJSON dicts),
    page by page."""
    import urllib.parse
    import urllib.request

    features = []
    offset = 0
    while True:
        if check is not None:
            check()
        params = urllib.parse.urlencode({
            "where": "1=1",
            "geometry": "{},{},{},{}".format(*frame),
            "geometryType": "esriGeometryEnvelope",
            "inSR": EPSG,
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "code,waldfunktion",
            "outSR": EPSG,
            "resultOffset": offset,
            "resultRecordCount": PAGE,
            "f": "geojson",
        })
        request = urllib.request.Request(
            "{}/{}/query?{}".format(SERVICE, layer_id, params),
            headers={"User-Agent": _USER_AGENT},
        )
        # A fixed https address (the state's map service).
        with urllib.request.urlopen(  # nosec B310
            request, timeout=120
        ) as response:
            data = json.load(response)
        if "error" in data:
            raise RuntimeError(str(data["error"]))
        page = data.get("features") or []
        features.extend(page)
        more = data.get("exceededTransferLimit") or (
            data.get("properties") or {}
        ).get("exceededTransferLimit")
        if not more or not page:
            return features
        offset += len(page)


def _symbol(hatch, color, outline, outline_pt):
    from qgis.core import (
        QgsFillSymbol,
        QgsLinePatternFillSymbolLayer,
        QgsLineSymbol,
        QgsSimpleFillSymbolLayer,
        QgsSimpleLineSymbolLayer,
    )
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QColor

    width = outline_pt * PT_MM
    symbol = QgsFillSymbol()
    symbol.deleteSymbolLayer(0)
    if hatch == "solid":
        fill = QgsSimpleFillSymbolLayer(QColor(color))
        fill.setStrokeStyle(Qt.PenStyle.NoPen)
        symbol.appendSymbolLayer(fill)
    else:
        layer = QgsLinePatternFillSymbolLayer()
        layer.setLineAngle(ANGLES[hatch])
        layer.setDistance(HATCH_SPACING_MM)
        layer.setSubSymbol(QgsLineSymbol.createSimple(
            {"color": color, "width": "{:.2f}".format(width)}
        ))
        symbol.appendSymbolLayer(layer)
    symbol.appendSymbolLayer(QgsSimpleLineSymbolLayer(QColor(outline), width))
    return symbol


def _write_style(path, layer_name, qml_path, style):
    from qgis.core import (
        QgsCategorizedSymbolRenderer,
        QgsRendererCategory,
        QgsSingleSymbolRenderer,
        QgsVectorLayer,
    )

    layer = QgsVectorLayer(
        "{}|layername={}".format(path, layer_name), layer_name, "ogr"
    )
    if isinstance(style, dict):
        renderer = QgsCategorizedSymbolRenderer("code", [
            QgsRendererCategory(
                code, _symbol(hatch, color, outline, 0.6), label
            )
            for code, (label, hatch, color, outline) in style.items()
        ])
    else:
        renderer = QgsSingleSymbolRenderer(_symbol(*style))
    layer.setRenderer(renderer)
    if not isinstance(style, dict) and style[0] == "solid":
        from qgis.PyQt.QtGui import QPainter

        layer.setOpacity(FILL_OPACITY)
        layer.setBlendMode(
            QPainter.CompositionMode.CompositionMode_Multiply
        )
    layer.saveNamedStyle(qml_path)
    layer = None


def _swatch(hatch, color, outline, outline_pt):
    return {
        "outline": outline,
        "outline_mm": outline_pt * PT_MM,
        "hatch": None if hatch == "solid" else color,
        "hatch_mm": outline_pt * PT_MM,
        "angle": ANGLES.get(hatch, 0.0),
        "fill": color if hatch == "solid" else None,
        "fill_opacity": FILL_OPACITY,
    }


def _style_text(hatch, color, outline, outline_pt):
    pattern = (
        "fill {} (layer {:.0%}, multiply)".format(color, FILL_OPACITY)
        if hatch == "solid"
        else "hatch {} {:g}°".format(color, ANGLES[hatch])
    )
    return "outline {} {:.2f} mm, {}".format(
        outline, outline_pt * PT_MM, pattern
    )


def legend_rows(keys=None):
    rows = []
    for _id, key, (en, ja, de), style in FUNCTIONS:
        if keys is not None and key not in keys:
            continue
        if isinstance(style, dict):
            for code, (label, hatch, color, outline) in style.items():
                rows.append({
                    "swatch": _swatch(hatch, color, outline, 0.6),
                    "name": "{} {} / {}".format(ja, label.split(" / ")[1],
                                                label.split(" / ")[0]),
                    "description": "{} (code {})".format(de, code),
                    "style": _style_text(hatch, color, outline, 0.6),
                })
        else:
            rows.append({
                "swatch": _swatch(*style),
                "name": "{} / {}".format(ja, en),
                "description": de,
                "style": _style_text(*style),
            })
    return rows


def write_legend(path, keys=None):
    from .. import legend_pdf

    legend_pdf.write(
        path,
        "森林の働きの図 凡例 / Forest functions (Bavaria) legend",
        "QLAE の既定のスタイル（配布元のスタイル）。書き出した後にスタイルを"
        "変えた場合は、この色と見比べてください。 / The default style QLAE "
        "applies (the publisher's); if the style was changed after export, "
        "compare with these colours.",
        legend_rows(keys),
        [CREDIT[1], CREDIT[0], "Service: " + SERVICE],
    )


def write(folder, folder_member, gt, width, height, wkt, check=None):
    """Fetch each function over the frame into a GeoPackage, with its
    default style; the layers for the manifest and a record."""
    from osgeo import gdal

    gdal.UseExceptions()
    frame = _frame(gt, width, height, wkt)
    path = os.path.join(folder, "forest_functions.gpkg")
    if os.path.exists(path):
        os.remove(path)
    layers, counts = [], {}
    for layer_id, key, (en, ja, _de), style in FUNCTIONS:
        features = _query(layer_id, frame, check)
        counts[key] = len(features)
        if not features:
            continue
        source = os.path.join(folder, "_{}.geojson".format(key))
        with open(source, "w", encoding="utf-8") as handle:
            json.dump({
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {
                    "name": "urn:ogc:def:crs:EPSG::{}".format(EPSG)}},
                "features": features,
            }, handle)
        gdal.VectorTranslate(
            path, source, format="GPKG", layerName=key,
            accessMode="update" if os.path.exists(path) else None,
            srcSRS="EPSG:{}".format(EPSG), dstSRS="EPSG:{}".format(EPSG),
        )
        os.remove(source)
        _write_style(path, key, os.path.join(folder, key + ".qml"), style)
        layers.append({
            "name": (en, ja),
            "member": folder_member + "/forest_functions.gpkg",
            "kind": "vector",
            "role": "reference",
            "layer": key,
            "style": "{}/{}.qml".format(folder_member, key),
            "visible": False,
            "credit": CREDIT,
            "legend": folder_member + "/forest_functions_legend.pdf",
        })
    if layers:
        write_legend(
            os.path.join(folder, "forest_functions_legend.pdf"),
            {key for key, count in counts.items() if count},
        )
    return layers, {"service": SERVICE, "polygons": counts}
