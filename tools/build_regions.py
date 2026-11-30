# -*- coding: utf-8 -*-
"""Make the region outlines shipped with the plugin (terrain/data/regions/).

For the developer. Reads BKG's VG2500 (Verwaltungsgebiete 1:2 500 000,
GeoPackage in UTM 32N, from https://daten.gdz.bkg.bund.de/produkte/vg/vg2500/)
and writes the outline of each German state with a DEM source, simplified.
The data is under dl-de/by-2-0; README states the credit and that the
outlines were simplified.

The Netherlands: the national boundary (Landgebied) of PDOK's Bestuurlijke
Gebieden (Kadaster, from the BRK), CC BY 4.0, read from its WFS.

Nagano: the 2025 N03 administrative area from MLIT's National Land Numerical
Information, simplified to 100 m in EPSG:6676.
Shizuoka: the 2025 N03 administrative area, simplified to 100 m in EPSG:6676.

Run from the folder holding the plugin's folder:
    python3 -m quick_landscape_analysis_explorer.tools.build_regions \\
        DE_VG2500.gpkg YEAR
    python3 -m quick_landscape_analysis_explorer.tools.build_regions \\
        --netherlands YEAR
    python3 -m quick_landscape_analysis_explorer.tools.build_regions \\
        --nagano N03-20250101_20_GML.zip
    python3 -m quick_landscape_analysis_explorer.tools.build_regions \\
        --shizuoka N03-20250101_22_GML.zip
YEAR: the year the data was obtained (for the credit).
"""

import json
import os
import re
import sys

from osgeo import ogr

# Source key -> state name (GEN) in VG2500.
STATES = {"rlp_dgm1": "Rheinland-Pfalz", "by_dgm1": "Bayern"}
# Simplified to this many metres: an outline, not a boundary to measure.
TOLERANCE_M = 100.0


def main(path, year):
    folder = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "terrain",
        "data",
        "regions",
    )
    os.makedirs(folder, exist_ok=True)
    source = ogr.Open(path)
    layer = source.GetLayerByName("vg2500_lan")
    for key, name in STATES.items():
        shapes = [
            feature.GetGeometryRef().Clone()
            for feature in layer
            if feature.GetField("GEN") == name
        ]
        layer.ResetReading()
        outline = shapes[0]
        for shape in shapes[1:]:
            outline = outline.Union(shape)
        outline = outline.SimplifyPreserveTopology(TOLERANCE_M)
        # Whole metres are enough for an outline.
        wkt = re.sub(
            r"(\d+)\.\d+", lambda match: match.group(1), outline.ExportToWkt()
        )
        target = os.path.join(folder, key + ".json")
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "key": key,
                    "name": name,
                    "epsg": 25832,
                    "wkt": wkt,
                    "source": ('BKG VG2500 (Verwaltungsgebiete 1:2 500 '
                               '000), simplified'),
                    "credit": "© BKG ({}) dl-de/by-2-0".format(year),
                },
                handle,
            )
        print(
            "{}: {} vertices, {} bytes".format(
                key, wkt.count(","), os.path.getsize(target)
            )
        )


NL_WFS = (
    'https://service.pdok.nl/kadaster/bestuurlijkegebieden/wfs/v1_0?servi'
    'ce=WFS'
    '&version=2.0.0&request=GetFeature&typeNames=bestuurlijkegebieden:Lan'
    'dgebied'
    "&outputFormat=application/json&srsName=EPSG:28992"
)
NL_TOLERANCE_M = 50.0


def nagano(zip_path):
    """Make the outline from MLIT's Nagano N03 administrative polygons."""
    from osgeo import osr

    filename = os.path.basename(zip_path).removesuffix("_GML.zip")
    shape_path = "/vsizip/{}/{}.shp".format(
        os.path.abspath(zip_path), filename
    )
    source = ogr.Open(shape_path)
    if source is None:
        raise ValueError("Could not open Nagano N03 shapefile: " + shape_path)
    shapes = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in source.GetLayer(0):
        shapes.AddGeometry(feature.GetGeometryRef().Clone())
    outline = shapes.UnionCascaded()
    from_crs = osr.SpatialReference()
    from_crs.ImportFromEPSG(4326)
    from_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    to_crs = osr.SpatialReference()
    to_crs.ImportFromEPSG(6676)
    to_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    outline.Transform(osr.CoordinateTransformation(from_crs, to_crs))
    outline = outline.SimplifyPreserveTopology(TOLERANCE_M)
    # Whole metres suffice for this visual guide and keep the file small.
    wkt = re.sub(
        r"-?\d+\.\d+",
        lambda match: str(round(float(match.group()))),
        outline.ExportToWkt(),
    )
    folder = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "terrain", "data", "regions",
    )
    for key in ("nagano_sabo", "nagano_rinmu"):
        target = os.path.join(folder, key + ".json")
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "key": key,
                    "name": "Nagano Prefecture",
                    "epsg": 6676,
                    "wkt": wkt,
                    "source": (
                        "MLIT National Land Numerical Information N03 "
                        "(2025), simplified"
                    ),
                    "credit": "国土交通省 国土数値情報 行政区域データ（2025年）を加工",
                },
                handle,
                ensure_ascii=False,
            )
        print("{}: {} vertices, {} bytes".format(
            key, wkt.count(","), os.path.getsize(target)
        ))


def shizuoka(zip_path):
    """Make the browsing outline from MLIT's Shizuoka N03 polygons."""
    from osgeo import osr

    archive = os.path.abspath(zip_path)
    filename = os.path.basename(archive).removesuffix("_GML.zip")
    shape_path = "/vsizip/{}/{}.shp".format(archive, filename)
    source = ogr.Open(shape_path)
    if source is None:
        raise ValueError(
            "Could not open Shizuoka N03 shapefile: " + shape_path
        )
    layer = source.GetLayer(0)
    from_crs = layer.GetSpatialRef()
    from_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    to_crs = osr.SpatialReference()
    to_crs.ImportFromEPSG(6676)
    to_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(from_crs, to_crs)
    polygons = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in layer:
        geometry = feature.GetGeometryRef().Clone()
        geometry.Transform(transform)
        if ogr.GT_Flatten(geometry.GetGeometryType()) == ogr.wkbMultiPolygon:
            for index in range(geometry.GetGeometryCount()):
                polygons.AddGeometry(geometry.GetGeometryRef(index))
        else:
            polygons.AddGeometry(geometry)
    outline = polygons.UnionCascaded().SimplifyPreserveTopology(TOLERANCE_M)
    if not outline.IsValid():
        raise ValueError("Shizuoka outline is invalid")
    folder = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "terrain", "data", "regions",
    )
    target = os.path.join(folder, "vs_lp.json")
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "key": "vs_lp",
                "name": "Shizuoka Prefecture",
                "epsg": 6676,
                "wkt": outline.ExportToWkt(),
                "source": (
                    "MLIT National Land Numerical Information N03 "
                    "(2025), simplified"
                ),
                "credit": "国土交通省 国土数値情報 行政区域データ（2025年）を加工",
            },
            handle,
            ensure_ascii=False,
        )
    print("vs_lp: {} vertices, {} bytes".format(
        outline.ExportToWkt().count(","), os.path.getsize(target)
    ))


def netherlands(year):
    import urllib.request

    folder = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "terrain",
        "data",
        "regions",
    )
    request = urllib.request.Request(
        NL_WFS, headers={"User-Agent": "QGIS plugin developer"}
    )
    with urllib.request.urlopen(  # nosec B310
        request, timeout=120
    ) as response:
        data = json.loads(response.read().decode("utf-8"))
    outline = ogr.CreateGeometryFromJson(
        json.dumps(data["features"][0]["geometry"])
    )
    outline = outline.SimplifyPreserveTopology(NL_TOLERANCE_M)
    wkt = re.sub(
        r"(\d+)\.\d+", lambda match: match.group(1), outline.ExportToWkt()
    )
    target = os.path.join(folder, "ahn_dtm.json")
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "key": "ahn_dtm",
                "name": "Nederland",
                "epsg": 28992,
                "wkt": wkt,
                "source": ('PDOK Bestuurlijke Gebieden, Landgebied '
                           '(Kadaster, BRK), simplified'),
                "credit": ('Bestuurlijke Gebieden: Kadaster '
                           '(PDOK), CC BY 4.0 ({})').format(
                    year
                ),
            },
            handle,
        )
    print(
        "ahn_dtm: {} vertices, {} bytes".format(
            wkt.count(","), os.path.getsize(target)
        )
    )


if __name__ == "__main__":
    if sys.argv[1] == "--netherlands":
        netherlands(sys.argv[2])
    elif sys.argv[1] == "--nagano":
        nagano(sys.argv[2])
    elif sys.argv[1] == "--shizuoka":
        shizuoka(sys.argv[2])
    else:
        main(sys.argv[1], sys.argv[2])
