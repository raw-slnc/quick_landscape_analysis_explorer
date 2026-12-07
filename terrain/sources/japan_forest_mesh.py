# -*- coding: utf-8 -*-
"""The Forestry Agency's national forest resource mesh (全国森林資源メッシュ)
for Japan's regional analysis, with the GSI DEM1A 1 m (japan_regional.py).

The data: the mesh's vector tiles (fr_mesh20m_pbf_2025, published at zoom
13 to 16), read over the analysis frame at zoom 15: the same cells and
values as zoom 16 (checked on 2026-12-07), with fewer requests. A tile with
no forest is not published (404) and is skipped. The forests are the
national forests and the private forests of the regional forest plans.

The cells are 20 m squares (of the plane rectangular system of the place).
A cell crossing a tile's edge comes in pieces, one in each tile; they are
joined back into the cell by their id (mvt_id, the same in each tile). The
ids repeat between the sheets the mesh was made from, so only pieces of one
id lying side by side are joined. The cells whose centre is in the frame
are kept, in the frame's CRS, as the tiles give them (rounded to about
0.25 m).

Their values are kept as published (the data dictionary of the Forestry
Agency: 林種, 森林簿樹種1-3, 林齢, 森林簿年月日, 樹冠高, レーザ解析樹種, 立木密度,
平均標高, 計測年月日; a tile leaves out a column it has no data for, and
that is left empty), and two are added:
- 塗りの樹種: the species the cell is coloured by. 森林簿樹種1: the register
  gives the species in the order of their shares, not the shares, so the
  first is the largest. Where the register has none, the laser's species.
- 樹種の数: how many species the cell has over 森林簿樹種1-3 and
  レーザ解析樹種. The laser's その他N and その他L are its way of writing
  その他針葉樹 and 広葉樹, and are counted as them.

The default style is the author's colouring of species, "KAWAI STYLE" (the
colours the author has long used in practice, named in honour of Mr.
Kawai; not an official scheme), filled. The mesh has about fifteen species
names for the whole country, so each is put in one of its groups (①-⑦).
Over the fill, thin black lines for a cell with more than one species: 2
hatched, 3 cross-hatched, 4 dotted, aligned to the map so that they run on
across the cells. The layer is drawn multiplied at 40% (LAYER_OPACITY), so
that the relief maps under it show through. It is an ordinary QGIS style:
the user may change it.
"""

import math
import os

TILE_URL = (
    "https://rinya-tiles.geospatial.jp/fr_mesh20m_pbf_2025/{z}/{x}/{y}.pbf"
)
ZOOM = 15
# Pieces of one id are joined when their envelopes are this close (EPSG:3857
# units: they share an edge, so 0 but for the rounding).
JOIN_GAP = 1.0
_USER_AGENT = "Quick Landscape Analysis Explorer (QGIS plugin)"
RETRIES = 2

LAYER = "forest_mesh"
FILE = "forest_mesh.gpkg"
FILL_FIELD = "塗りの樹種"
COUNT_FIELD = "樹種の数"
# (name, OGR type) as published, then the two added.
FIELDS = (
    ("林種", "str"),
    ("森林簿樹種1", "str"),
    ("森林簿樹種2", "str"),
    ("森林簿樹種3", "str"),
    ("林齢", "int"),
    ("森林簿年月日", "str"),
    ("樹冠高", "real"),
    ("レーザ解析樹種", "str"),
    ("立木密度", "real"),
    ("平均標高", "real"),
    ("計測年月日", "str"),
)
ADDED = ((FILL_FIELD, "str"), (COUNT_FIELD, "int"))
REGISTER = ("森林簿樹種1", "森林簿樹種2", "森林簿樹種3")
LASER = "レーザ解析樹種"
# The laser's way of writing the register's names.
SAME = {"その他N": "その他針葉樹", "その他L": "広葉樹"}

# KAWAI STYLE: (group, (Japanese, English) heading), and each species as
# the mesh writes it: (name, group, colour, English).
GROUPS = (
    (1, ("① 杉・桧（主流）", "1 Sugi and hinoki (main)")),
    (2, ("② 準主流の針葉樹", "2 Other main conifers")),
    (3, ("③ 第三次", "3 Third conifers")),
    (4, ("④ その他広（面積の広い広葉樹）", "4 Broadleaves")),
    (5, ("⑤ 竹", "5 Bamboo")),
    (6, ("⑥ しいたけ原木等に利用できる樹種", "6 Trees for shiitake logs")),
    (7, ("⑦ 特殊な分類", "7 Other land")),
)
SPECIES = (
    ("スギ", 1, "#ff9e17", "Sugi (Japanese cedar)"),
    ("ヒノキ類", 1, "#fafaaf", "Hinoki (Japanese cypress)"),
    ("マツ類", 2, "#ff2323", "Pines"),
    ("カラマツ", 2, "#e93a34", "Japanese larch"),
    ("トドマツ", 2, "#d2536a", "Todo fir"),
    ("エゾマツ", 2, "#e93a34", "Ezo spruce"),
    ("その他針葉樹", 2, "#ff2323", "Other conifers"),
    ("ヒバ", 3, "#cb5cb7", "Hiba (Thujopsis)"),
    ("広葉樹", 4, "#31e1c1", "Broadleaves"),
    ("タケ", 5, "#1ce611", "Bamboo"),
    ("クヌギ", 6, "#2323ff", "Kunugi (sawtooth oak)"),
    ("伐採跡地", 7, "#aaaaaa", "Felled"),
    ("新植地", 7, "#aaaaaa", "Newly planted"),
    ("針広混交林", 7, "#aaaaaa", "Mixed conifer and broadleaf"),
    ("その他", 7, "#aaaaaa", "Other"),
)
# A name not in SPECIES (the data changed): drawn white with a grey outline,
# so it shows and can be looked up.
UNKNOWN_COLOR = "#ffffff"
UNKNOWN_OUTLINE = "#888888"
# The lines over a cell with more than one species (mm).
MIX_COLOR = "#000000"
MIX_LINE_MM = 0.1
MIX_SPACING_MM = 1.5
MIX_DOT_MM = 0.35
# (lowest count, pattern, (Japanese, English) label)
MIXES = (
    (2, "hatch", ("2種：斜線", "2 species: hatched")),
    (3, "cross", ("3種：網目", "3 species: cross-hatched")),
    (4, "dots", ("4種：点", "4 species: dotted")),
)
# The layer is drawn multiplied at this opacity, so that the relief maps
# under it show through.
LAYER_OPACITY = 0.4

PAGE_URL = "https://www.geospatial.jp/ckan/organization/rinya"
LICENCE_URL = (
    "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0"
)
# The form the Forestry Agency asks for (its notes on PDL1.0), with the
# processing named apart from the source.
CREDIT = (
    "Source: Forestry Agency of Japan, national forest resource mesh "
    "({page}), PDL1.0 ({licence}); processed with Quick Landscape Analysis "
    "Explorer (20 m cells rebuilt from the vector tiles, cut to the area, "
    "the number of species added)".format(page=PAGE_URL, licence=LICENCE_URL),
    "出典：林野庁「全国森林資源メッシュ」（{page}）、PDL1.0（{licence}）を"
    "もとに Quick Landscape Analysis Explorer で加工（ベクトルタイルから"
    "20 mのマスを組み直し、範囲で切り出し、樹種の数を追加）".format(
        page=PAGE_URL, licence=LICENCE_URL
    ),
)
# From the mesh's terms of use, for the legend.
NOTICE = (
    "From forest registers (made at 1/5,000, mostly from aerial photos) and "
    "laser surveys, as of the date of each (森林簿年月日, 計測年月日): not the "
    "present state, and with errors. It does not match the land register "
    "or prove ownership, boundaries or areas.",
    "森林簿（主に空中写真の判読、縮尺1/5,000）と航空レーザ解析をもとにした、"
    "それぞれの整備時点（森林簿年月日・計測年月日）の情報です。現況ではなく、"
    "誤差もあります。登記と一致するものではなく、所有・境界・面積を証明する"
    "ものではありません。",
)


def species_count(values):
    """How many species a cell has over the register and the laser."""
    names = {values.get(name) for name in REGISTER if values.get(name)}
    laser = values.get(LASER)
    if laser:
        names.add(SAME.get(laser, laser))
    return len(names)


def fill_species(values):
    """The species a cell is coloured by: 森林簿樹種1, else the laser's."""
    first = values.get(REGISTER[0])
    if first:
        return first
    laser = values.get(LASER)
    return SAME.get(laser, laser) if laser else None


def _tile_range(lon0, lat0, lon1, lat1, zoom=ZOOM):
    n = 2 ** zoom

    def x(lon):
        return int((lon + 180.0) / 360.0 * n)

    def y(lat):
        lat = max(-85.0, min(85.0, lat))
        return int(
            (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
        )

    return x(lon0), y(lat1), x(lon1), y(lat0)


def _srs(epsg=None, wkt=None):
    from osgeo import osr

    srs = osr.SpatialReference()
    if wkt:
        srs.ImportFromWkt(wkt)
    else:
        srs.ImportFromEPSG(epsg)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _frame_lonlat(gt, width, height, wkt):
    """The analysis frame's lon/lat box (its edges densified)."""
    from osgeo import osr

    transform = osr.CoordinateTransformation(_srs(wkt=wkt), _srs(4326))
    points = []
    for i in range(11):
        t = i / 10.0
        points += [
            (gt[0] + gt[1] * width * t, gt[3]),
            (gt[0] + gt[1] * width * t, gt[3] + gt[5] * height),
            (gt[0], gt[3] + gt[5] * height * t),
            (gt[0] + gt[1] * width, gt[3] + gt[5] * height * t),
        ]
    done = transform.TransformPoints(points)
    lons = [p[0] for p in done]
    lats = [p[1] for p in done]
    return min(lons), min(lats), max(lons), max(lats)


def _fetch(z, x, y):
    """A tile's bytes, or None when it is not published (no forest)."""
    import time
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": _USER_AGENT}
    )
    for attempt in range(RETRIES + 1):
        try:
            # A fixed https address (the Forestry Agency's tiles).
            with urllib.request.urlopen(  # nosec B310
                request, timeout=60
            ) as response:
                data = response.read()
            # Sent gzipped (Content-Encoding: gzip): unpacked here, not left
            # to GDAL.
            if data[:2] == b"\x1f\x8b":
                import gzip

                data = gzip.decompress(data)
            return data or None
        except urllib.error.HTTPError as error:
            if error.code in (204, 404):
                return None
            if error.code < 500 or attempt == RETRIES:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == RETRIES:
                raise
        time.sleep(2.0 * (attempt + 1))
    return None


def _features(data, z, x, y):
    """[(mvt_id, polygon in EPSG:3857, {field: value})] of a tile's
    features (a cell, or the piece of it inside the tile)."""
    from osgeo import gdal

    name = "/vsimem/qlae_forest_mesh_{}_{}_{}.pbf".format(z, x, y)
    gdal.FileFromMemBuffer(name, data)
    try:
        dataset = gdal.OpenEx(
            name,
            gdal.OF_VECTOR,
            open_options=["Z={}".format(z), "X={}".format(x),
                          "Y={}".format(y)],
        )
        out = []
        for layer in dataset:
            definition = layer.GetLayerDefn()
            names = [
                definition.GetFieldDefn(i).GetName()
                for i in range(definition.GetFieldCount())
            ]
            wanted = [name for name, _kind in FIELDS if name in names]
            has_id = "mvt_id" in names
            for feature in layer:
                geometry = feature.GetGeometryRef()
                if geometry is None or geometry.IsEmpty():
                    continue
                values = {}
                for field in wanted:
                    index = feature.GetFieldIndex(field)
                    if feature.IsFieldSet(index) and not feature.IsFieldNull(
                        index
                    ):
                        values[field] = feature.GetField(index)
                identifier = feature.GetField("mvt_id") if has_id else None
                out.append((identifier, geometry.Clone(), values))
        dataset = None
        return out
    finally:
        gdal.Unlink(name)


def _near(a, b):
    """Whether two envelopes (xmin, xmax, ymin, ymax) touch or nearly."""
    return (
        a[0] <= b[1] + JOIN_GAP and b[0] <= a[1] + JOIN_GAP
        and a[2] <= b[3] + JOIN_GAP and b[2] <= a[3] + JOIN_GAP
    )


def read_cells(gt, width, height, wkt, check=None, report=None):
    """The mesh's cells over the frame: ([(polygon in the frame's CRS,
    values)], record)."""
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    lon0, lat0, lon1, lat1 = _frame_lonlat(gt, width, height, wkt)
    tx0, ty0, tx1, ty1 = _tile_range(lon0, lat0, lon1, lat1)
    tiles = [
        (x, y) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)
    ]
    # mvt_id -> [[envelope, [pieces], values]]: the pieces of one cell
    # share its id and lie side by side (the same id elsewhere is another
    # sheet's cell).
    groups = {}
    loose = []
    published = 0
    for number, (x, y) in enumerate(tiles, start=1):
        if check is not None:
            check()
        if report is not None:
            report(
                "Fetching the forest resource mesh... {}/{}".format(
                    number, len(tiles)
                )
            )
        data = _fetch(ZOOM, x, y)
        if not data:
            continue
        published += 1
        for identifier, geometry, values in _features(data, ZOOM, x, y):
            envelope = geometry.GetEnvelope()
            if identifier is None:
                loose.append([envelope, [geometry], values])
                continue
            clusters = groups.setdefault(identifier, [])
            for cluster in clusters:
                if _near(cluster[0], envelope):
                    cluster[1].append(geometry)
                    old = cluster[0]
                    cluster[0] = (
                        min(old[0], envelope[0]), max(old[1], envelope[1]),
                        min(old[2], envelope[2]), max(old[3], envelope[3]),
                    )
                    break
            else:
                clusters.append([envelope, [geometry], values])
    transform = osr.CoordinateTransformation(_srs(3857), _srs(wkt=wkt))
    xmin = gt[0]
    xmax = gt[0] + gt[1] * width
    ymax = gt[3]
    ymin = gt[3] + gt[5] * height
    cells = []
    joined = 0
    for _envelope, pieces, values in [
        cluster for clusters in groups.values() for cluster in clusters
    ] + loose:
        if len(pieces) == 1:
            cell = pieces[0]
        else:
            joined += 1
            union = ogr.Geometry(ogr.wkbMultiPolygon)
            for piece in pieces:
                for part in _polygons(piece):
                    union.AddGeometry(part)
            cell = union.UnionCascaded()
        cell.Transform(transform)
        centre = cell.Centroid()
        if xmin <= centre.GetX() <= xmax and ymin <= centre.GetY() <= ymax:
            cells.append((cell, values))
    return cells, {
        "tiles": len(tiles),
        "tiles_published": published,
        "cells_joined": joined,
    }


def _polygons(geometry):
    from osgeo import ogr

    kind = ogr.GT_Flatten(geometry.GetGeometryType())
    if kind == ogr.wkbPolygon:
        return [geometry]
    if kind == ogr.wkbMultiPolygon:
        return [
            geometry.GetGeometryRef(i)
            for i in range(geometry.GetGeometryCount())
        ]
    return []


def _value(kind, value):
    if value is None or value == "":
        return None
    try:
        if kind == "int":
            return int(float(value))
        if kind == "real":
            return float(value)
    except (TypeError, ValueError):
        return None
    return str(value)


def write_cells(path, cells, wkt):
    """The cells as a GeoPackage layer in the frame's CRS; the number
    written."""
    from osgeo import ogr

    driver = ogr.GetDriverByName("GPKG")
    if os.path.exists(path):
        driver.DeleteDataSource(path)
    data = driver.CreateDataSource(path)
    layer = data.CreateLayer(LAYER, _srs(wkt=wkt), ogr.wkbMultiPolygon)
    types = {"str": ogr.OFTString, "int": ogr.OFTInteger,
             "real": ogr.OFTReal}
    for name, kind in FIELDS + ADDED:
        layer.CreateField(ogr.FieldDefn(name, types[kind]))
    definition = layer.GetLayerDefn()
    layer.StartTransaction()
    for geometry, values in cells:
        feature = ogr.Feature(definition)
        feature.SetGeometry(ogr.ForceToMultiPolygon(geometry))
        for name, kind in FIELDS:
            value = _value(kind, values.get(name))
            if value is not None:
                feature.SetField(name, value)
        fill = fill_species(values)
        if fill:
            feature.SetField(FILL_FIELD, fill)
        feature.SetField(COUNT_FIELD, species_count(values))
        layer.CreateFeature(feature)
    layer.CommitTransaction()
    data = None
    return len(cells)


def _quoted(text):
    return "'{}'".format(text.replace("'", "''"))


def _fill_symbol(color, outline=None):
    from qgis.core import QgsFillSymbol

    # Without an outline, neighbouring cells leave hairline gaps when drawn
    # small (antialiasing): a hairline of the fill's own colour closes them.
    properties = {"color": color, "outline_color": color,
                  "outline_width": "0", "outline_style": "solid"}
    if outline:
        properties = {"color": color, "outline_color": outline,
                      "outline_width": "0.1", "outline_style": "solid"}
    return QgsFillSymbol.createSimple(properties)


def _viewport(layer):
    """Patterns aligned to the map, so they run on across the cells."""
    from qgis.core import Qgis

    if hasattr(layer, "setCoordinateReference"):
        layer.setCoordinateReference(Qgis.SymbolCoordinateReference.Viewport)
    return layer


def _mix_symbol(pattern):
    from qgis.core import (
        QgsFillSymbol,
        QgsLinePatternFillSymbolLayer,
        QgsLineSymbol,
        QgsMarkerSymbol,
        QgsPointPatternFillSymbolLayer,
    )

    symbol = QgsFillSymbol()
    symbol.deleteSymbolLayer(0)
    if pattern == "dots":
        layer = QgsPointPatternFillSymbolLayer()
        layer.setDistanceX(MIX_SPACING_MM)
        layer.setDistanceY(MIX_SPACING_MM)
        layer.setSubSymbol(QgsMarkerSymbol.createSimple({
            "name": "circle", "color": MIX_COLOR,
            "size": "{:g}".format(MIX_DOT_MM), "outline_style": "no",
        }))
        symbol.appendSymbolLayer(_viewport(layer))
        return symbol
    for angle in (45.0, 135.0) if pattern == "cross" else (45.0,):
        layer = QgsLinePatternFillSymbolLayer()
        layer.setLineAngle(angle)
        layer.setDistance(MIX_SPACING_MM)
        layer.setSubSymbol(QgsLineSymbol.createSimple(
            {"color": MIX_COLOR, "width": "{:g}".format(MIX_LINE_MM)}
        ))
        symbol.appendSymbolLayer(_viewport(layer))
    return symbol


def _renderer():
    """The species' fills (KAWAI STYLE), then the lines for the number of
    species, in one flat list: no headings (a rule without a symbol leaves
    an empty swatch in the layer panel; the groups are in the manual and
    the legend PDF)."""
    from qgis.core import QgsRuleBasedRenderer

    Rule = QgsRuleBasedRenderer.Rule
    root = Rule(None)
    known = []
    for name, _group, color, english in SPECIES:
        known.append(name)
        root.appendChild(Rule(
            _fill_symbol(color), 0, 0,
            '"{}" = {}'.format(FILL_FIELD, _quoted(name)),
            "{} / {}".format(name, english),
        ))
    root.appendChild(Rule(
        _fill_symbol(UNKNOWN_COLOR, UNKNOWN_OUTLINE), 0, 0,
        '"{f}" IS NOT NULL AND "{f}" NOT IN ({names})'.format(
            f=FILL_FIELD, names=", ".join(_quoted(n) for n in known)
        ),
        "上記以外の樹種 / Species not listed above",
    ))
    for index, (lowest, pattern, (label_ja, label_en)) in enumerate(MIXES):
        last = index == len(MIXES) - 1
        expression = (
            '"{}" >= {}'.format(COUNT_FIELD, lowest)
            if last
            else '"{}" = {}'.format(COUNT_FIELD, lowest)
        )
        root.appendChild(Rule(
            _mix_symbol(pattern), 0, 0, expression,
            "{} / {}".format(label_ja, label_en),
        ))
    return QgsRuleBasedRenderer(root)


def write_style(path, qml_path):
    from qgis.core import QgsVectorLayer
    from qgis.PyQt.QtGui import QPainter

    layer = QgsVectorLayer(
        "{}|layername={}".format(path, LAYER), LAYER, "ogr"
    )
    layer.setRenderer(_renderer())
    layer.setOpacity(LAYER_OPACITY)
    layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
    layer.saveNamedStyle(qml_path)
    layer = None


def legend_rows():
    """The rows of the default style's legend (terrain/legend_pdf.py)."""
    rows = []
    headings = dict(GROUPS)
    for name, group, color, english in SPECIES:
        rows.append({
            "swatch": {"fill": color, "outline": "#666666",
                       "outline_mm": 0.1, "layer_opacity": LAYER_OPACITY},
            "name": "{} / {}".format(name, english),
            "description": "{} / {}".format(*headings[group]),
            "style": "fill {}".format(color),
        })
    rows.append({
        "swatch": {"fill": UNKNOWN_COLOR, "outline": UNKNOWN_OUTLINE,
                   "outline_mm": 0.1, "layer_opacity": LAYER_OPACITY},
        "name": "上記以外の樹種 / Species not listed above",
        "description": "上の15の樹種名のどれでもないもの（データの更新で"
                       "名前が変わった・増えた場合） / A species name other "
                       "than the 15 above (if an update of the data renamed "
                       "or added one)",
        "style": "fill {}, outline {}".format(
            UNKNOWN_COLOR, UNKNOWN_OUTLINE
        ),
    })
    for lowest, pattern, (label_ja, label_en) in MIXES:
        swatch = {"fill": "#ffffff", "outline": "#666666", "outline_mm": 0.1,
                  "hatch_mm": MIX_LINE_MM, "layer_opacity": LAYER_OPACITY}
        if pattern == "dots":
            swatch["dots"] = MIX_COLOR
            swatch["dot_mm"] = MIX_DOT_MM
            style = "dots {} {:g} mm, every {:g} mm".format(
                MIX_COLOR, MIX_DOT_MM, MIX_SPACING_MM)
        else:
            swatch["hatch"] = MIX_COLOR
            swatch["angles"] = [45.0, 135.0] if pattern == "cross" else [45.0]
            style = "lines {} {:g} mm, {}, every {:g} mm".format(
                MIX_COLOR, MIX_LINE_MM,
                "45° and 135°" if pattern == "cross" else "45°",
                MIX_SPACING_MM)
        rows.append({
            "swatch": swatch,
            "name": "{} / {}".format(label_ja, label_en),
            "description": "森林簿樹種1〜3とレーザ解析樹種で数えた樹種の数"
                           "（塗りの上に重ねる） / Species over the register "
                           "and the laser, drawn over the fill",
            "style": style,
        })
    return rows


def write_legend(path):
    from .. import legend_pdf

    legend_pdf.write(
        path,
        "全国森林資源メッシュ 凡例 / National forest resource mesh legend",
        "QLAE の既定のスタイル（KAWAI STYLE：作者が実務で慣習的に使ってきた"
        "配色で、公式の区分ではありません）。塗りは森林簿樹種1（無ければレーザ"
        "解析樹種）。書き出した後にスタイルを変えた場合は、この色と見比べて"
        "ください。 / The default style QLAE applies (KAWAI STYLE: the "
        "author's colours from practice, not an official scheme), filled by "
        "森林簿樹種1 (else the laser's species).",
        legend_rows(),
        [CREDIT[1], NOTICE[1], NOTICE[0]],
    )


def write(folder, folder_member, gt, width, height, wkt, check=None,
          report=None):
    """Fetch the mesh over the frame and write it with its default style
    and legend; the layers for the manifest and a record."""
    cells, record = read_cells(gt, width, height, wkt, check, report)
    if not cells:
        return [], dict(record, cells=0)
    path = os.path.join(folder, FILE)
    count = write_cells(path, cells, wkt)
    write_style(path, os.path.join(folder, "forest_mesh.qml"))
    write_legend(os.path.join(folder, "forest_mesh_legend.pdf"))
    fills = {}
    mixes = {}
    unknown = set()
    names = {name for name, *_rest in SPECIES}
    for _geometry, values in cells:
        fill = fill_species(values) or ""
        fills[fill] = fills.get(fill, 0) + 1
        if fill and fill not in names:
            unknown.add(fill)
        mix = species_count(values)
        mixes[mix] = mixes.get(mix, 0) + 1
    record.update({
        "service": TILE_URL.split("/{z}")[0],
        "zoom": ZOOM,
        "cells": count,
        "fill_cells": {key or "(none)": value
                       for key, value in sorted(fills.items())},
        "species_in_cell": {str(key): value
                            for key, value in sorted(mixes.items())},
        "names_not_in_list": sorted(unknown),
    })
    layer = {
        "name": ("Forest resource mesh (Forestry Agency)",
                 "全国森林資源メッシュ（林野庁）"),
        "member": folder_member + "/" + FILE,
        "kind": "vector",
        "role": "reference",
        "layer": LAYER,
        "style": folder_member + "/forest_mesh.qml",
        "visible": False,
        "credit": CREDIT,
        "legend": folder_member + "/forest_mesh_legend.pdf",
    }
    return [layer], record
