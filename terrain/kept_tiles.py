# -*- coding: utf-8 -*-
"""What the folder of kept DEM tiles (core/dem_store.py, chosen in the
advanced settings) holds, for the DEM source "QLAE folder".

The tiles are named by source, year (or zoom level) and code, so where they
lie is known from the names alone. Where a GeoTIFF tile actually holds
heights is read once and kept beside it (valid_area_wkt): a published
tile can hold data in only part of its box (Nagano's Sabo tile G1-a7,
about a fifth), and the mesh should not promise the rest.
"""

import json
import os

import numpy as np
from osgeo import gdal, ogr

from . import gifu_grid, nagano_rinmu, nagano_sabo, vs_lp

# Source key -> (folder in the store, zoom level or None). GSI and
# Terrarium keep their map tiles by zoom level; the others by year (VS,
# Rhineland-Palatinate) or without one.
_FOLDERS = {
    "vs_lp": ("vs_lp", None),
    "nagano_sabo": ("nagano_sabo", None),
    "nagano_rinmu": ("nagano_rinmu", None),
    "gifu_grid": ("gifu_grid", None),
    "rlp_dgm1": ("rlp_dgm1", None),
    "by_dgm1": ("by_dgm1", None),
    # Chunks on a fixed grid (remote_dem._fetch_ogc), named column_row.
    "ahn_dtm": ("ahn_dtm", None),
    "ign_mnt": ("ign_lidarhd_mnt", None),
    "gsi:1m": ("gsi_dem1a", 17),
    "gsi:5m": ("gsi_dem5a", 15),
    "gsi:10m": ("gsi_dem", 14),
    "terrarium:2m": ("terrarium", 14),
    "terrarium:5m": ("terrarium", 13),
    "terrarium:10m": ("terrarium", 12),
}
_GSI_KEYS = ("gsi:1m", "gsi:5m", "gsi:10m")
# The chunk size of the sources read by area (remote_dem: chunk_px × cell).
_CHUNK_M = {"ahn_dtm": 500.0, "ign_mnt": 1000.0}
_YEARS = ("vs_lp", "rlp_dgm1")
WEB_MERCATOR_LIMIT = 20037508.3428


def _tile_names(folder, ext):
    """Codes of the finished tiles directly in ``folder``."""
    try:
        entries = os.listdir(folder)
    except OSError:
        return set()
    return {
        name[: -len(ext)]
        for name in entries
        if name.endswith(ext)
        and ".part-" not in name
        and not name.startswith(".")
    }


def codes(root, key):
    """{code: [year, ...] newest first} of the kept tiles of a source key
    (no year: [None]; GSI and Terrarium: the code is "x_y" at its zoom)."""
    if key == "gsi:best":
        found = {}
        for gsi_key in _GSI_KEYS:
            found.update(codes(root, gsi_key))
        return found
    folder, zoom = _FOLDERS[key]
    base = os.path.join(root, folder)
    if zoom is not None:
        return {
            code: [None]
            for code in _tile_names(os.path.join(base, str(zoom)), ".png")
        }
    found = {}
    if key in _YEARS:
        try:
            years = sorted(
                (int(name) for name in os.listdir(base) if name.isdigit()),
                reverse=True,
            )
        except OSError:
            years = []
        for year in years:
            for code in _tile_names(os.path.join(base, str(year)), ".tif"):
                found.setdefault(code, []).append(year)
        return found
    return {code: [None] for code in _tile_names(base, ".tif")}


def kept_sources(root):
    """[(source key, number of tiles)] that the folder holds, in the order
    of the DEM source list; GSI "best available" when any GSI is kept."""
    if not root or not os.path.isdir(root):
        return []
    out = []
    gsi_total = 0
    for key in _FOLDERS:
        count = len(codes(root, key))
        if not count:
            continue
        if key in _GSI_KEYS:
            if not gsi_total:
                out.append(["gsi:best", 0])
            gsi_total += count
        out.append([key, count])
    for item in out:
        if item[0] == "gsi:best":
            item[1] = gsi_total
    return [tuple(item) for item in out]


def _tile_bounds(key, code):
    """(xmin, ymin, xmax, ymax) of one kept tile in footprint_epsg(key)."""
    kind = key.partition(":")[0]
    if kind in ("gsi", "terrarium"):
        zoom = _FOLDERS[key][1]
        x, y = (int(part) for part in code.split("_"))
        size = 2.0 * WEB_MERCATOR_LIMIT / (2**zoom)
        left = -WEB_MERCATOR_LIMIT + x * size
        top = WEB_MERCATOR_LIMIT - y * size
        return left, top - size, left + size, top
    if key == "vs_lp":
        return vs_lp.tile_bbox(code)
    if key == "nagano_sabo":
        return nagano_sabo.tile_bbox(code)
    if key == "nagano_rinmu":
        return nagano_rinmu.tile_bbox(code)
    if key == "gifu_grid":
        return gifu_grid.tile_bbox(code)
    if key in _CHUNK_M:
        column, row = (int(part) for part in code.split("_"))
        step = _CHUNK_M[key]
        return column * step, row * step, (column + 1) * step, (row + 1) * step
    east, north = (int(part) for part in code.split("_"))  # German 1 km tiles
    return (
        east * 1000.0,
        north * 1000.0,
        east * 1000.0 + 1000.0,
        north * 1000.0 + 1000.0,
    )


def footprint_epsg(key):
    kind = key.partition(":")[0]
    if kind in ("gsi", "terrarium"):
        return 3857
    if kind in ("rlp_dgm1", "by_dgm1"):
        return 25832
    if key == "ahn_dtm":
        return 28992
    if key == "ign_mnt":
        return 2154
    if key == "gifu_grid":
        return 2449
    return 6676


# The cell (metres) of the area a kept tile holds heights in: coarse, so
# it is quick to read and draw; a cell with any height counts.
VALID_CELL_M = 10.0
_VALID_SUFFIX = ".valid.json"


def tile_paths(root, key):
    """[(code, path)] of the kept GeoTIFF tiles of a source key (the newest
    year of each); [] for the PNG map tiles (GSI, Terrarium)."""
    if key.partition(":")[0] in ("gsi", "terrarium"):
        return []
    folder = os.path.join(root, _FOLDERS[key][0])
    out = []
    for code, years in codes(root, key).items():
        year = years[0]
        base = folder if year is None else os.path.join(folder, str(year))
        out.append((code, os.path.join(base, code + ".tif")))
    return out


def _stamp(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return [stat.st_size, int(stat.st_mtime)]


def cached_valid_area_wkt(path):
    """valid_area_wkt's kept answer, or None when not worked out yet (or
    the tile changed since): reads no tile, so it suits the window."""
    stamp = _stamp(path)
    if stamp is None:
        return None
    try:
        with open(path + _VALID_SUFFIX, encoding="utf-8") as handle:
            kept = json.load(handle)
    except (OSError, ValueError):
        return None
    return kept.get("wkt") if kept.get("stamp") == stamp else None


def valid_area_wkt(path):
    """WKT, in the tile's own CRS, of where the GeoTIFF holds heights, on
    a VALID_CELL_M grid; "" when it holds none, None when unreadable.

    Kept beside the tile (<tile>.valid.json) with the tile's size and time,
    so each tile is read only once. Reads the whole tile the first time:
    for a worker thread."""
    cached = cached_valid_area_wkt(path)
    if cached is not None:
        return cached
    stamp = _stamp(path)
    if stamp is None:
        return None
    cache = path + _VALID_SUFFIX
    wkt = _valid_area(path)
    if wkt is None:
        return None
    try:
        with open(cache + ".part", "w", encoding="utf-8") as handle:
            json.dump({"stamp": stamp, "wkt": wkt}, handle)
        os.replace(cache + ".part", cache)
    except OSError:
        pass  # A read-only folder: computed again next time.
    return wkt


def _valid_area(path):
    ds = gdal.Open(path)
    if ds is None:
        return None
    gt = ds.GetGeoTransform()
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    step = max(1, int(round(VALID_CELL_M / abs(gt[1]))))
    rows = -(-ds.RasterYSize // step)
    cols = -(-ds.RasterXSize // step)
    mask = np.zeros((rows, cols), dtype=np.uint8)
    # Row bands of whole cells, so a large tile is not read at once.
    for top in range(0, ds.RasterYSize, step * 64):
        height = min(step * 64, ds.RasterYSize - top)
        values = band.ReadAsArray(0, top, ds.RasterXSize, height)
        valid = np.isfinite(values)
        if nodata is not None:
            valid &= values != nodata
        pad_rows = -(-height // step) * step - height
        pad_cols = cols * step - ds.RasterXSize
        valid = np.pad(valid, ((0, pad_rows), (0, pad_cols)))
        blocks = valid.reshape(-1, step, cols, step).any(axis=(1, 3))
        first = top // step
        mask[first:first + blocks.shape[0]] = blocks
    # The tile is closed now, before the caller writes beside it or the
    # analysis replaces it (Windows keeps an open file from both).
    band = None
    ds = None
    if not mask.any():
        return ""
    raster = gdal.GetDriverByName("MEM").Create(
        "", cols, rows, 1, gdal.GDT_Byte
    )
    raster.SetGeoTransform(
        (gt[0], gt[1] * step, 0.0, gt[3], 0.0, gt[5] * step)
    )
    raster.GetRasterBand(1).WriteArray(mask)
    vectors = ogr.GetDriverByName("Memory").CreateDataSource("")
    layer = vectors.CreateLayer("valid", geom_type=ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    band = raster.GetRasterBand(1)
    gdal.Polygonize(band, band, layer, 0, [])
    parts = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in layer:
        parts.AddGeometry(feature.GetGeometryRef().Clone())
    area = parts.UnionCascaded()
    return area.ExportToWkt() if area is not None else ""


def _box(xmin, ymin, xmax, ymax):
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in (
        (xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax), (xmin, ymin)
    ):
        ring.AddPoint_2D(x, y)
    box = ogr.Geometry(ogr.wkbPolygon)
    box.AddGeometry(ring)
    return box


def held_areas(root, key, bounds=None, pending=None):
    """[(box WKT, held WKT)] of the kept GeoTIFF tiles of a source key, in
    footprint_epsg(key): each tile's box and where it holds heights within
    it. bounds (xmin, ymin, xmax, ymax): only the tiles meeting it.

    pending: a list to collect the tiles not worked out yet instead of
    reading them (in the window); they are then left out."""
    out = []
    for code, path in tile_paths(root, key):
        try:
            box = _tile_bounds(key, code)
        except (ValueError, KeyError, IndexError):
            continue
        if bounds is not None and (
            box[2] < bounds[0] or box[0] > bounds[2]
            or box[3] < bounds[1] or box[1] > bounds[3]
        ):
            continue
        if pending is None:
            held = valid_area_wkt(path)
        else:
            held = cached_valid_area_wkt(path)
            if held is None:
                pending.append(path)
        if held is None:
            continue
        out.append((_box(*box).ExportToWkt(), held))
    return out


def footprint_wkt(root, key, pending=None):
    """The area the kept tiles of a source key cover, as WKT in
    footprint_epsg(key), or "" when none are kept. A GeoTIFF tile counts
    where it holds heights (valid_area_wkt), not its whole box.

    pending: as in held_areas (the window): tiles not worked out yet are
    collected there and count as their whole box meanwhile."""
    keys = _GSI_KEYS if key == "gsi:best" else (key,)
    boxes = ogr.Geometry(ogr.wkbMultiPolygon)
    if keys[0].partition(":")[0] not in ("gsi", "terrarium"):
        waiting = [] if pending is not None else None
        held = held_areas(root, key, pending=waiting)
        if waiting:
            pending.extend(waiting)
            by_path = dict(
                (path, code) for code, path in tile_paths(root, key)
            )
            for path in waiting:
                try:
                    box = _box(*_tile_bounds(key, by_path[path]))
                except (ValueError, KeyError, IndexError):
                    continue
                held.append((box.ExportToWkt(), box.ExportToWkt()))
        for _box_wkt, area in held:
            geometry = ogr.CreateGeometryFromWkt(area) if area else None
            if geometry is None:
                continue
            for index in range(max(geometry.GetGeometryCount(), 1)):
                part = (
                    geometry.GetGeometryRef(index)
                    if geometry.GetGeometryType() == ogr.wkbMultiPolygon
                    else geometry
                )
                boxes.AddGeometry(part.Clone())
        if boxes.GetGeometryCount() == 0:
            return ""
        return boxes.UnionCascaded().ExportToWkt()
    for one in keys:
        for code in codes(root, one):
            try:
                xmin, ymin, xmax, ymax = _tile_bounds(one, code)
            except (ValueError, KeyError, IndexError):
                continue  # a file not named like a tile
            ring = ogr.Geometry(ogr.wkbLinearRing)
            for x, y in (
                (xmin, ymin),
                (xmax, ymin),
                (xmax, ymax),
                (xmin, ymax),
                (xmin, ymin),
            ):
                ring.AddPoint_2D(x, y)
            box = ogr.Geometry(ogr.wkbPolygon)
            box.AddGeometry(ring)
            boxes.AddGeometry(box)
    if boxes.GetGeometryCount() == 0:
        return ""
    return boxes.UnionCascaded().ExportToWkt()
