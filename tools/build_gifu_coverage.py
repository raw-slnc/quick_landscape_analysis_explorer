# -*- coding: utf-8 -*-
"""Build the Gifu sheet index and preview mesh from the prefecture GIS.

The input JSON is the union of the four area-search responses for map 7,
layer 168, with ``scf=5`` and ``shm=1`` (intersecting polygons). The GIS
requires a separate user agreement before the search can be made. The
second input is MLIT's 2025 Gifu N03 administrative boundary ZIP.

Usage: python3 -m quick_landscape_analysis_explorer.tools.build_gifu_coverage \
    /tmp/gifu_raw_index.json /tmp/N03-20250101_21_GML.zip
"""

import datetime
import json
import math
import os
import re
import sys

from osgeo import ogr, osr

from ..terrain import coverage

_ROOT = os.path.dirname(os.path.dirname(__file__))
_URL = re.compile(r'href="(https://wgm-gifu\.info-mapping\.com/hyoukou/'
                  r'GRID/07([A-Z]{2}\d{3})_grid\.zip)"', re.I)


def build(raw_path, boundary_zip):
    with open(raw_path, encoding="utf-8") as handle:
        records = json.load(handle)
    geographic = osr.SpatialReference()
    geographic.ImportFromEPSG(4326)
    geographic.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    projected = osr.SpatialReference()
    projected.ImportFromEPSG(2449)
    projected.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(geographic, projected)
    sheets = {}
    for record in records:
        fields = {field["field_name"]: field["field_value"]
                  for field in record["records"]}
        link = _URL.search(fields.get("FIELD013") or "")
        if not link:
            continue
        code = record["Nm"]
        if code.upper() != link.group(2).upper():
            raise ValueError("Grid link disagrees with sheet " + code)
        centre = record["Cnt_Bldd"]
        x, y, _ = transform.TransformPoint(centre["X"], centre["Y"])
        column = math.floor(x / 2000)
        row = -math.floor(y / 1500) - 1
        if (abs(x - (column * 2000 + 1000)) > 1
                or abs(y - (-row * 1500 - 750)) > 1):
            raise ValueError("Unexpected sheet centre: " + code)
        sheets[code] = [column, row]
    if not sheets:
        raise ValueError("No published Gifu grids were found")
    if len(set(map(tuple, sheets.values()))) != len(sheets):
        raise ValueError("Two Gifu sheet codes occupy one grid cell")

    today = datetime.date.today().isoformat()
    path = os.path.join(_ROOT, "terrain", "data", "gifu_sheet_index.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"date": today,
                   "source": "Gifu elevation data map 7, layer 168",
                   "sheets": dict(sorted(sheets.items()))},
                  handle, ensure_ascii=False, separators=(",", ":"))
    grid = coverage.Coverage.from_cells(
        "gifu_grid", set(map(tuple, sheets.values())), today, len(sheets)
    )
    coverage.save(grid, os.path.join(_ROOT, "terrain", "data", "coverage"))

    archive = os.path.abspath(boundary_zip)
    shape = os.path.basename(archive).replace("_GML.zip", ".shp")
    layer = ogr.Open("/vsizip/" + archive + "/" + shape)
    if layer is None:
        raise OSError("Could not open Gifu boundary ZIP")
    features = layer.GetLayer(0)
    features.GetSpatialRef().SetAxisMappingStrategy(
        osr.OAMS_TRADITIONAL_GIS_ORDER
    )
    to_projected = osr.CoordinateTransformation(
        features.GetSpatialRef(), projected
    )
    polygons = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in features:
        geometry = feature.GetGeometryRef().Clone()
        geometry.Transform(to_projected)
        if ogr.GT_Flatten(geometry.GetGeometryType()) == ogr.wkbMultiPolygon:
            for index in range(geometry.GetGeometryCount()):
                polygons.AddGeometry(geometry.GetGeometryRef(index))
        else:
            polygons.AddGeometry(geometry)
    # Municipality polygons share edges. Dissolve them before simplifying;
    # simplifying each polygon separately leaves overlapping boundaries.
    outline = polygons.UnionCascaded().SimplifyPreserveTopology(300)
    if not outline.IsValid():
        raise ValueError("Gifu outline is invalid")
    with open(os.path.join(_ROOT, "terrain", "data", "regions",
                           "gifu_grid.json"), "w", encoding="utf-8") as handle:
        json.dump({"epsg": 2449, "wkt": outline.ExportToWkt()}, handle)
    return len(sheets)


if __name__ == "__main__":
    print("Gifu published grid sheets:", build(sys.argv[1], sys.argv[2]))
