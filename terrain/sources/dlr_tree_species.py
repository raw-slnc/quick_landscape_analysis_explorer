# -*- coding: utf-8 -*-
"""DLR Tree Species Germany 2022 for Germany's regional analysis.

The dominant tree species of the forest in 10 m cells (Sentinel-1/2, DLR,
CC BY 4.0), one Cloud-Optimized GeoTIFF for Germany in ETRS89 / LAEA
Europe (EPSG:3035), read over HTTP for the analysis frame only.

The cells are not changed: the window covering the frame is cut out on the
published grid (no resampling) and its cells are turned into polygons as
they are (no merging of small patches: the published classification is
kept). Two layers: the species, and the canopy cover loss (value 666) on
its own. The polygons stay in EPSG:3035, the data's own CRS.

The default style takes the published colours (the QML DLR publishes
beside the data) for the outline and a hatching of each class, not a fill,
so the terrain under it stays readable. It is an ordinary QGIS style: the
user may change it.
"""

import os

URL = (
    "https://download.geoservice.dlr.de/TREE_SPECIES_DE/files/"
    "treespecies_de_2022.tif"
)
EPSG = 3035
NODATA = 999
LOSS = 666

# (value, English, German, scientific, published colour, conifer)
SPECIES = (
    (0, "Pine", "Kiefer", "Pinus", "#becd46", True),
    (1, "Spruce", "Fichte", "Picea", "#50b978", True),
    (2, "Douglas fir", "Douglasie", "Pseudotsuga menziesii", "#5f7387",
     True),
    (3, "Larch", "Lärche", "Larix", "#3cb4c8", True),
    (4, "Fir", "Tanne", "Abies", "#1e6405", True),
    (5, "Beech", "Buche", "Fagus sylvatica", "#e6323c", False),
    (6, "Oak", "Eiche", "Quercus", "#f0dc00", False),
    (7, "Birch", "Birke", "Betula", "#bea078", False),
    (8, "Alder", "Erle", "Alnus", "#fa8c3c", False),
    (9, "Other", "Sonstige", "", "#be64c8", False),
)
SPECIES_JA = {
    0: "マツ", 1: "トウヒ", 2: "ダグラスファー", 3: "カラマツ", 4: "モミ",
    5: "ブナ", 6: "ナラ", 7: "カバノキ", 8: "ハンノキ", 9: "その他",
}
LOSS_COLOR = "#000000"
LOSS_NAME = ("Canopy cover loss", "Kronenverlust", "樹冠の消失")

CREDIT = (
    "Tree Species Germany 2022 © DLR, CC BY 4.0 (cut to the area and "
    "turned into polygons)",
    "Tree Species Germany 2022 © DLR、CC BY 4.0（範囲で切り出しポリゴン化）",
)

# The default style: outline width and hatching (mm).
OUTLINE_MM = 0.2
HATCH_MM = 0.15
HATCH_SPACING_MM = 2.0
CONIFER_ANGLE = 45.0
BROADLEAF_ANGLE = 135.0


def _window(gt, width, height, wkt):
    """The analysis frame (the DEM's) in EPSG:3035: (xmin, ymin, xmax,
    ymax)."""
    from osgeo import gdal, osr

    gdal.UseExceptions()
    source = osr.SpatialReference()
    source.ImportFromWkt(wkt)
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target = osr.SpatialReference()
    target.ImportFromEPSG(EPSG)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(source, target)
    xs, ys = [], []
    # The frame's edges, densified: a straight edge bends in another CRS.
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


def _open():
    from osgeo import gdal

    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
    return gdal.Open("/vsicurl/" + URL)


def read_cells(gt, width, height, wkt):
    """The published cells covering the frame: (array, geotransform)."""
    import math

    dataset = _open()
    cgt = dataset.GetGeoTransform()
    xmin, ymin, xmax, ymax = _window(gt, width, height, wkt)
    col0 = max(0, int(math.floor((xmin - cgt[0]) / cgt[1])) - 1)
    row0 = max(0, int(math.floor((ymax - cgt[3]) / cgt[5])) - 1)
    col1 = min(
        dataset.RasterXSize, int(math.ceil((xmax - cgt[0]) / cgt[1])) + 1
    )
    row1 = min(
        dataset.RasterYSize, int(math.ceil((ymin - cgt[3]) / cgt[5])) + 1
    )
    if col1 <= col0 or row1 <= row0:
        return None, None
    cells = dataset.GetRasterBand(1).ReadAsArray(
        col0, row0, col1 - col0, row1 - row0
    )
    window_gt = (
        cgt[0] + col0 * cgt[1], cgt[1], 0.0,
        cgt[3] + row0 * cgt[5], 0.0, cgt[5],
    )
    dataset = None
    return cells, window_gt


def _polygons(cells, window_gt, keep, path, layer_name, fields):
    """The cells whose value is in ``keep`` as polygons (one for each
    connected patch of a value), into a layer of the GeoPackage ``path``;
    the number of polygons."""
    import numpy as np
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    ogr.UseExceptions()
    # None in the frame (often the canopy cover loss): no layer. Polygonize
    # making no polygon leaves a transaction open in some GDAL (3.13), and
    # the next StartTransaction fails.
    if not np.isin(cells, list(keep)).any():
        return 0
    values = np.where(np.isin(cells, list(keep)), cells, NODATA).astype(
        np.int16
    )
    raster = gdal.GetDriverByName("MEM").Create(
        "", values.shape[1], values.shape[0], 1, gdal.GDT_Int16
    )
    raster.SetGeoTransform(window_gt)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(EPSG)
    raster.SetProjection(srs.ExportToWkt())
    band = raster.GetRasterBand(1)
    band.WriteArray(values)
    band.SetNoDataValue(NODATA)
    driver = ogr.GetDriverByName("GPKG")
    data = (
        driver.Open(path, 1) if os.path.exists(path)
        else driver.CreateDataSource(path)
    )
    layer = data.CreateLayer(layer_name, srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("value", ogr.OFTInteger))
    gdal.Polygonize(band, band.GetMaskBand(), layer, 0)
    for name, _values in fields:
        field = ogr.FieldDefn(name, ogr.OFTString)
        layer.CreateField(field)
    layer.StartTransaction()
    count = 0
    for feature in layer:
        value = feature.GetField("value")
        for name, by_value in fields:
            feature.SetField(name, by_value.get(value, ""))
        layer.SetFeature(feature)
        count += 1
    layer.CommitTransaction()
    data = None
    raster = None
    return count


def _hatched_symbol(color, angle, outline_mm=None, hatch_mm=None):
    """An outline and a hatching of one colour, no fill."""
    from qgis.core import (
        QgsFillSymbol,
        QgsLinePatternFillSymbolLayer,
        QgsLineSymbol,
        QgsSimpleLineSymbolLayer,
    )
    from qgis.PyQt.QtGui import QColor

    symbol = QgsFillSymbol()
    symbol.deleteSymbolLayer(0)
    hatch = QgsLinePatternFillSymbolLayer()
    hatch.setLineAngle(angle)
    hatch.setDistance(HATCH_SPACING_MM)
    line = QgsLineSymbol.createSimple(
        {"color": color, "width": str(hatch_mm or HATCH_MM)}
    )
    hatch.setSubSymbol(line)
    symbol.appendSymbolLayer(hatch)
    outline = QgsSimpleLineSymbolLayer(
        QColor(color), outline_mm or OUTLINE_MM
    )
    symbol.appendSymbolLayer(outline)
    return symbol


def _write_style(path, layer_name, qml_path, categories):
    """The default style (categorized by value) as a QML beside the data:
    categories = [(value, label, colour, angle)]."""
    from qgis.core import (
        QgsCategorizedSymbolRenderer,
        QgsRendererCategory,
        QgsVectorLayer,
    )

    layer = QgsVectorLayer(
        "{}|layername={}".format(path, layer_name), layer_name, "ogr"
    )
    renderer = QgsCategorizedSymbolRenderer(
        "value",
        [
            QgsRendererCategory(value, _hatched_symbol(color, angle), label)
            for value, label, color, angle in categories
        ],
    )
    layer.setRenderer(renderer)
    layer.saveNamedStyle(qml_path)
    layer = None


def legend_rows():
    """The rows of the default style's legend (terrain/legend_pdf.py): the
    species, then the canopy cover loss."""
    rows = []
    for value, en, de, latin, color, conifer in SPECIES:
        angle = CONIFER_ANGLE if conifer else BROADLEAF_ANGLE
        rows.append({
            "swatch": {
                "outline": color, "hatch": color, "angle": angle,
                "outline_mm": OUTLINE_MM, "hatch_mm": HATCH_MM,
            },
            "name": "{} / {}".format(SPECIES_JA[value], en),
            "description": ", ".join(p for p in (de, latin) if p),
            "style": "outline {c}, hatch {c} {a:g}°, no fill".format(
                c=color, a=angle
            ),
        })
    rows.append({
        "swatch": {
            "outline": LOSS_COLOR, "hatch": LOSS_COLOR,
            "angle": CONIFER_ANGLE,
            "outline_mm": OUTLINE_MM, "hatch_mm": HATCH_MM,
        },
        "name": "{} / {}".format(LOSS_NAME[2], LOSS_NAME[0]),
        "description": LOSS_NAME[1],
        "style": "outline {c}, hatch {c} {a:g}°, no fill".format(
            c=LOSS_COLOR, a=CONIFER_ANGLE
        ),
    })
    return rows


def write_legend(path):
    """The default style's legend as a PDF (to go with a GeoPDF)."""
    from .. import legend_pdf

    legend_pdf.write(
        path,
        "樹種（DLR 2022）凡例 / Tree species (DLR 2022) legend",
        "QLAE の既定のスタイル（色は DLR の公開スタイル）。書き出した後に"
        "スタイルを変えた場合は、この色と見比べてください。 / The default "
        "style QLAE applies (colours from DLR's published style); if the "
        "style was changed after export, compare with these colours.",
        legend_rows(),
        [
            CREDIT[1],
            CREDIT[0],
            "Values as published (10 m cells, not merged): " + URL,
        ],
    )


def write(folder, folder_member, gt, width, height, wkt):
    """Fetch, turn into polygons and style; the layers for the manifest and
    a record."""
    cells, window_gt = read_cells(gt, width, height, wkt)
    if cells is None:
        return [], {"cells": 0}
    path = os.path.join(folder, "tree_species.gpkg")
    if os.path.exists(path):
        os.remove(path)
    names_en = {value: en for value, en, *_rest in SPECIES}
    names_ja = dict(SPECIES_JA)
    german = {value: de for value, _en, de, *_rest in SPECIES}
    scientific = {value: latin for value, _en, _de, latin, *_r in SPECIES}
    species_count = _polygons(
        cells, window_gt, set(names_en), path, "species",
        (("name", names_en), ("name_ja", names_ja), ("name_de", german),
         ("scientific", scientific)),
    )
    loss_count = _polygons(
        cells, window_gt, {LOSS}, path, "canopy_loss",
        (("name", {LOSS: LOSS_NAME[0]}), ("name_ja", {LOSS: LOSS_NAME[2]}),
         ("name_de", {LOSS: LOSS_NAME[1]})),
    )
    # The styles of the layers made only.
    if species_count:
        _write_style(
            path, "species", os.path.join(folder, "tree_species.qml"),
            [
                (value, "{} / {}".format(de, SPECIES_JA[value]), color,
                 CONIFER_ANGLE if conifer else BROADLEAF_ANGLE)
                for value, _en, de, _latin, color, conifer in SPECIES
            ],
        )
    if loss_count:
        _write_style(
            path, "canopy_loss", os.path.join(folder, "canopy_loss.qml"),
            [(LOSS, "{} / {}".format(LOSS_NAME[1], LOSS_NAME[2]),
              LOSS_COLOR, CONIFER_ANGLE)],
        )
    if species_count or loss_count:
        write_legend(os.path.join(folder, "tree_species_legend.pdf"))
    legend = folder_member + "/tree_species_legend.pdf"
    member = folder_member + "/tree_species.gpkg"
    layers = []
    if species_count:
        layers.append({
            "name": ("Tree species (DLR 2022)", "樹種（DLR 2022）"),
            "member": member,
            "kind": "vector",
            "role": "reference",
            "layer": "species",
            "style": folder_member + "/tree_species.qml",
            "visible": False,
            "credit": CREDIT,
            "legend": legend,
        })
    if loss_count:
        layers.append({
            "name": ("Canopy cover loss (DLR 2022)", "樹冠の消失（DLR 2022）"),
            "member": member,
            "kind": "vector",
            "role": "reference",
            "layer": "canopy_loss",
            "style": folder_member + "/canopy_loss.qml",
            "visible": False,
            "credit": CREDIT,
            "legend": legend,
        })
    import numpy as np

    total = int(cells.size)
    record = {
        "source": URL,
        "cells": total,
        "species_polygons": species_count,
        "loss_polygons": loss_count,
        "loss_share": round(float((cells == LOSS).sum()) / total, 4)
        if total else 0.0,
        "forest_share": round(
            float(np.isin(cells, [s[0] for s in SPECIES]).sum()) / total, 4
        ) if total else 0.0,
    }
    return layers, record
