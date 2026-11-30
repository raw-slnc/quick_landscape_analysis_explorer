# -*- coding: utf-8 -*-
"""岐阜県「標高データマップ」の図郭別グリッドをDEMへ変換する。

索引は県GISの公開レイヤー168から2026-11-30に取得した図郭番号と位置。
配布ZIP内は統一形式ではない。LEM+説明CSV、座標付きTXT/CSV、時には
グリッドZIPに点群のみという図郭もある。利用可能な格子だけを変換する。

ZIPの中は測量ごとのフォルダ（例「治第3102号…」「平成25年度…」）に
分かれ、同じ測量のLEMとTXTが別フォルダ（02_CSV形式／01_Text形式）に
入ることもある。測量×解像度ごとにLEMを優先し、無ければTXTを使う。
一番細かい解像度を基準の格子にし、新しい測量から順に重ね、残った
空きを粗い解像度のLEMで埋める（粗いTXTは数百MBになり得るため使わない）。

座標系は平面直角座標系第VII系。GeoTIFFは EPSG:2449（JGD2000）で書く。
JGD2011（EPSG:6675）との差は岐阜県では数cmで、図郭ごとに座標系を
変えると結合時に再標本化が起きるため、すべて同じ座標系にそろえる。
説明CSVに測地系の項目は無いため、区画左下の緯度経度と平面直角座標を
突き合わせ、JGD（GRS80）で合わない図郭（旧日本測地系など）は使わない。

座標付きTXTは「番号,Y(東西),X(南北),標高,フラグ」でマス目の中心
（2026-11-30、07LC294・07LC392・07LD301で確認）。列の順・点の位置は
念のため毎回判定する。フラグは -9999／0／1 の3種。-9999 の点は標高が
入っていてもLEMでは欠測なので、欠測として扱いLEMとそろえる。0 と 1 は
標高がLEMと一致し、0 は細かい格子ほど多い（0.5 mで約半数、5 mで0.1%）
ことから「マス内に地表の計測点が無く補間した」と推定（定義の文書は
未確認）。どちらも使う。
"""

import contextlib
import io
import json
import os
import re
import struct
import unicodedata
import urllib.request
import zipfile
import zlib

import numpy as np
from osgeo import gdal, osr

from .remote_zip import Cancelled, RemoteZipFile

_INDEX = os.path.join(
    os.path.dirname(__file__), "data", "gifu_sheet_index.json"
)
_BASE = "https://wgm-gifu.info-mapping.com/hyoukou/GRID/07{}_grid.zip"
_NAME = re.compile(r"_((?:0?5|0\.5|1|5))g\.(lem|txt|csv)$", re.I)
_RESOLUTION = {"05": 0.5, "0.5": 0.5, "1": 1.0, "5": 5.0}
_ERA = re.compile(r"(平成|令和|H|R)\s*(\d{1,2})\s*年", re.I)
_WESTERN_YEAR = re.compile(r"((?:19|20)\d{2})\s*年")
_NODATA = -9999.0
_EPSG = 2449
_USER_AGENT = "QGIS QLAE"
_index_cache = None


def _index():
    global _index_cache
    if _index_cache is None:
        with open(_INDEX, encoding="utf-8") as handle:
            _index_cache = json.load(handle)["sheets"]
    return _index_cache


def tile_bbox(code):
    col, row = _index()[code]
    left, top = col * 2000.0, -row * 1500.0
    return left, top - 1500.0, left + 2000.0, top


def tiles_for_extent(xmin, ymin, xmax, ymax):
    found = []
    for code in _index():
        left, bottom, right, top = tile_bbox(code)
        if left < xmax and right > xmin and bottom < ymax and top > ymin:
            found.append(code)
    return found


# ---------------------------------------------------------------- ZIP layout

def _survey_of(name):
    """The survey folder right under 07XXnnn_grid/ ("" when none)."""
    parts = name.split("/")
    return parts[1] if len(parts) > 2 else ""


def _layers(archive):
    """One grid per survey and resolution: its LEM, else its point text.

    A CSV beside a LEM of the same name is that LEM's metadata, not
    points. Returns dicts with survey, res, kind ("lem"/"points"), name
    and metadata."""
    names = archive.namelist()
    lower = {n.lower(): n for n in names}
    best = {}
    for name in names:
        match = _NAME.search(name)
        if not match or archive.getinfo(name).file_size == 0:
            continue
        res = _RESOLUTION[match.group(1).lower()]
        ext = match.group(2).lower()
        stem = name[:-4].lower()
        if ext == "lem":
            metadata = lower.get(stem + ".csv")
            if not metadata:
                continue
            rank = 0
        elif (name.lower().endswith("_org.txt")
              or (ext == "csv" and stem + ".lem" in lower)):
            continue
        else:
            metadata = ""
            rank = 1 if ext == "txt" else 2
        key = (_survey_of(name), res)
        item = (rank, name, metadata)
        if key not in best or item < best[key]:
            best[key] = item
    return [
        {"survey": survey, "res": res,
         "kind": "lem" if rank == 0 else "points",
         "name": name, "metadata": metadata}
        for (survey, res), (rank, name, metadata) in best.items()
    ]


def _folder_year(survey):
    """The year in a survey folder name such as 平成25年度, or 0."""
    text = unicodedata.normalize("NFKC", survey)
    era = _ERA.search(text)
    if era:
        base = 1988 if era.group(1) in ("平成", "H", "h") else 2018
        return base + int(era.group(2))
    western = _WESTERN_YEAR.search(text)
    return int(western.group(1)) if western else 0


def _survey_years(archive, layers):
    """Survey -> year, from its LEM metadata or else its folder name."""
    years = {}
    for layer in layers:
        if layer["metadata"]:
            year = _survey_year(archive, layer["metadata"])
            years[layer["survey"]] = max(years.get(layer["survey"], 0), year)
    for layer in layers:
        if not years.get(layer["survey"]):
            years[layer["survey"]] = _folder_year(layer["survey"])
    return years


# ------------------------------------------------------------- LEM metadata

def _metadata_fields(data):
    info = {}
    for line in data.decode("cp932", "replace").splitlines():
        if "," in line:
            key, value = line.split(",", 1)
            info[key.strip()] = value.strip()
    return info


def _dms(value):
    """ddmmss.sss (as written in the LEM metadata) to degrees."""
    value = float(value)
    degrees = int(value // 10000)
    minutes = int((value % 10000) // 100)
    return degrees + minutes / 60.0 + (value - degrees * 10000
                                       - minutes * 100) / 3600.0


def _check_datum(info):
    """Refuse sheets whose corners are not on JGD (GRS80).

    The metadata has no datum field, but gives the lower-left corner both
    in latitude/longitude and in plane coordinates. On JGD the two agree
    within centimetres; on the old Tokyo datum (Bessel) by about 5 m in
    Gifu, and the grid itself would lie hundreds of metres off."""
    try:
        lat = _dms(info["区画左下の緯度"])
        lon = _dms(info["区画左下の経度"])
        north = int(info["区画左下X座標"]) / 100.0
        east = int(info["区画左下Y座標"]) / 100.0
    except (KeyError, ValueError):
        return  # Older metadata without corners: nothing to compare.
    plane = osr.SpatialReference()
    plane.ImportFromEPSG(_EPSG)
    plane.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    geographic = plane.CloneGeogCS()
    geographic.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    x, y, _z = osr.CoordinateTransformation(
        geographic, plane
    ).TransformPoint(lon, lat)
    if abs(x - east) > 1.0 or abs(y - north) > 1.0:
        raise ValueError("Grid corners are not on JGD")


def _metadata(data):
    info = _metadata_fields(data)
    _check_datum(info)
    try:
        zone = int(info["平面直角座標系番号"])
        width = int(info["東西方向の点数"])
        height = int(info["南北方向の点数"])
        resolution = float(info["東西方向のデータ間隔"])
        left = int(info["区画左下Y座標"]) / 100.0
        top = int(info["区画右上X座標"]) / 100.0
    except KeyError as error:
        raise ValueError("LEM metadata lacks {}".format(error)) from None
    if zone != 7:
        raise ValueError("Unexpected plane rectangular zone")
    if (width > 5000 or height > 4000 or width <= 0 or height <= 0
            or resolution not in (0.5, 1.0, 5.0)):
        raise ValueError("Unexpected grid dimensions")
    return width, height, resolution, left, top


def _survey_year(archive, metadata):
    info = _metadata_fields(archive.read(metadata))
    years = []
    for key in ("測量年", "修正年"):
        digits = re.match(r"\d{4}", info.get(key, ""))
        if digits:
            years.append(int(digits.group(0)))
    return max(years, default=0)


# ----------------------------------------------------------------- rasters

def _mem(values, left, top, resolution):
    height, width = values.shape
    ds = gdal.GetDriverByName("MEM").Create(
        "", width, height, 1, gdal.GDT_Float32
    )
    ds.SetGeoTransform((left, resolution, 0, top, 0, -resolution))
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(_EPSG)
    ds.SetProjection(crs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(_NODATA)
    band.WriteArray(values)
    return ds


def _raster(path, left, top, resolution, values):
    height, width = values.shape
    driver = gdal.GetDriverByName("GTiff")
    ds = driver.Create(
        path, width, height, 1, gdal.GDT_Float32,
        options=["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=3"],
    )
    if ds is None:
        raise OSError("Could not create Gifu DEM GeoTIFF")
    ds.SetGeoTransform((left, resolution, 0, top, 0, -resolution))
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(_EPSG)
    ds.SetProjection(crs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(_NODATA)
    band.WriteArray(values)
    ds.FlushCache()
    ds = None
    return path


def _on_base(grid, base_shape, left, top, resolution):
    """A layer's (values, left, top, res) on the base grid.

    Same grid: as it is. Otherwise resampled bilinearly (a coarser fill,
    or points that sit on the grid lines)."""
    values, grid_left, grid_top, grid_res = grid
    if (grid_res == resolution and grid_left == left and grid_top == top
            and values.shape == base_shape):
        return values
    height, width = base_shape
    warped = gdal.Warp(
        "", _mem(values, grid_left, grid_top, grid_res), format="MEM",
        outputBounds=(left, top - height * resolution,
                      left + width * resolution, top),
        width=width, height=height, resampleAlg="bilinear",
        srcNodata=_NODATA, dstNodata=_NODATA,
    )
    if warped is None:
        raise ValueError("Could not resample a Gifu grid")
    return warped.GetRasterBand(1).ReadAsArray().astype(np.float32)


# --------------------------------------------------------------------- LEM

def _lem_row(payload, width):
    """One LEM row of 5-character fields in 0.1 m; blank fields are empty."""
    if len(payload) != width * 5:
        raise ValueError("Unexpected LEM row length")
    fields = np.char.strip(np.frombuffer(payload, dtype="S5"))
    fields[fields == b""] = b"-9999"
    try:
        parsed = fields.astype(np.float32) / 10.0
    except ValueError:
        raise ValueError("Unreadable LEM value") from None
    parsed[(parsed < -100) | (parsed > 5000)] = _NODATA
    return parsed


def _lem_array(archive, name, metadata, cancel_cb):
    width, height, res, left, top = _metadata(archive.read(metadata))
    values = np.full((height, width), _NODATA, dtype=np.float32)
    rows_read = 0
    # Read the member in one go: over HTTP Range, streaming it line by
    # line would mean many small requests.
    for row, line in enumerate(io.BytesIO(archive.read(name))):
        if cancel_cb and row % 32 == 0 and cancel_cb():
            raise Cancelled("download cancelled")
        if row >= height:
            break
        values[row] = _lem_row(line[10:].rstrip(b"\r\n"), width)
        rows_read += 1
    if rows_read != height:
        raise ValueError("Incomplete LEM grid")
    return (width, height, res, left, top), values


def _lem_grid(archive, layer, code, cancel_cb, progress_cb):
    total = archive.getinfo(layer["name"]).compress_size
    if progress_cb:
        progress_cb("downloading", code, (0, total))
    info, values = _lem_array(
        archive, layer["name"], layer["metadata"], cancel_cb
    )
    if progress_cb:
        progress_cb("downloading", code, (total, total))
    return values, info[3], info[4], info[2]


# ------------------------------------------------------------- point text

def _open_range(url, start, end):
    request = urllib.request.Request(url, headers={
        "User-Agent": _USER_AGENT,
        "Range": "bytes={}-{}".format(start, end),
    })
    # A fixed https address of the prefecture's server.
    response = urllib.request.urlopen(request, timeout=120)  # nosec B310
    if response.status != 206:
        response.close()
        raise ValueError("The server ignored a byte-range request")
    return response


def _fetch_member(url, info, path, code, cancel_cb, progress_cb):
    """Save one member's compressed bytes with a single Range request."""
    with _open_range(url, info.header_offset,
                     info.header_offset + 29) as response:
        head = response.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError("Unexpected ZIP local header")
    name_length, extra_length = struct.unpack("<HH", head[26:30])
    start = info.header_offset + 30 + name_length + extra_length
    total = info.compress_size
    done = 0
    with _open_range(url, start, start + total - 1) as response, \
            open(path, "wb") as output:
        while True:
            if cancel_cb and cancel_cb():
                raise Cancelled("download cancelled")
            block = response.read(1024 * 1024)
            if not block:
                break
            output.write(block)
            done += len(block)
            if progress_cb:
                progress_cb("downloading", code, (done, total))
    if done != total:
        raise ValueError("Incomplete ZIP member download")


def _member_blocks(path, info, cancel_cb):
    """Whole lines of a saved member, a few MB at a time.

    The CRC is checked once the member has been read to the end."""
    if info.compress_type == zipfile.ZIP_DEFLATED:
        inflater = zlib.decompressobj(-15)
    elif info.compress_type == zipfile.ZIP_STORED:
        inflater = None
    else:
        raise ValueError("Unsupported ZIP compression")
    crc = 0
    rest = b""
    with open(path, "rb") as handle:
        while True:
            if cancel_cb and cancel_cb():
                raise Cancelled("download cancelled")
            block = handle.read(1024 * 1024)
            if block:
                data = inflater.decompress(block) if inflater else block
            else:
                data = inflater.flush() if inflater else b""
            crc = zlib.crc32(data, crc)
            data = rest + data
            cut = data.rfind(b"\n") + 1
            if not block:
                cut = len(data)
            rest = data[cut:]
            if cut:
                yield data[:cut]
            if not block:
                break
    if crc != info.CRC:
        raise ValueError("ZIP member CRC mismatch")


def _point_fields(line):
    """(first, second, z) of one point line, or None.

    Commas, spaces and tabs all separate fields. Five columns are taken as
    (number, a, b, z, flag) and four as (number, a, b, z). A flag of -9999
    marks a cell the LEM leaves empty: its z becomes no data."""
    cols = line.replace(b",", b" ").split()
    try:
        values = [float(value) for value in cols]
    except ValueError:
        return None
    if len(values) == 5 and values[4] == _NODATA:
        values[3] = _NODATA
    if len(values) in (4, 5):
        values = values[1:4]
    if len(values) != 3:
        return None
    return tuple(values)


def _point_layout(blocks, bounds, resolution):
    """How a point file lies on the sheet: (swap, node).

    swap: the first column is the northing (survey X) rather than the
    easting. node: points sit on the grid lines rather than at cell
    centres. Both are judged from the first points that fall on the sheet
    in only one reading: on sheets near the zone's diagonal (easting and
    northing ranges overlap), a point may fit both and tells nothing."""
    left, bottom, right, top = bounds
    margin = resolution

    def inside(x, y):
        return (left - margin <= x <= right + margin
                and bottom - margin <= y <= top + margin)

    votes_plain = votes_swap = 0
    fractions = []
    for block in blocks:
        for line in block.splitlines():
            fields = _point_fields(line)
            if fields is None:
                continue
            a, b, _z = fields
            plain, swapped = inside(a, b), inside(b, a)
            if plain == swapped:
                continue
            if plain:
                votes_plain += 1
                x = a
            else:
                votes_swap += 1
                x = b
            fractions.append(((x - left) / resolution) % 1.0)
        if len(fractions) >= 200:
            break
    if not fractions:
        return None
    swap = votes_swap > votes_plain
    on_line = sum(1 for f in fractions if min(f, 1.0 - f) < 0.1)
    return swap, on_line * 2 > len(fractions)


def _block_points(block):
    """(a, b, z) arrays of a block, parsed at once when its rows agree."""
    tokens = block.replace(b",", b" ").split()
    first = block.split(b"\n", 1)[0].replace(b",", b" ").split()
    columns = len(first)
    lines = block.count(b"\n") + (0 if block.endswith(b"\n") else 1)
    if columns in (3, 4, 5) and tokens and len(tokens) == columns * lines:
        try:
            table = np.array(tokens).astype(np.float64).reshape(-1, columns)
        except ValueError:
            table = None
        if table is not None:
            if columns == 3:
                return table[:, 0], table[:, 1], table[:, 2].copy()
            z = table[:, 3].copy()
            if columns == 5:
                z[table[:, 4] == _NODATA] = _NODATA
            return table[:, 1], table[:, 2], z
    rows = [fields for fields in map(_point_fields, block.splitlines())
            if fields is not None]
    if not rows:
        empty = np.empty(0)
        return empty, empty, empty
    table = np.array(rows, dtype=np.float64)
    return table[:, 0], table[:, 1], table[:, 2]


def _points_grid(url, info, layer, bounds, work_dir, code, cancel_cb,
                 progress_cb):
    """A point-text layer as (values, left, top, res), or None."""
    resolution = layer["res"]
    path = os.path.join(work_dir, code + "_points.deflate")
    try:
        _fetch_member(url, info, path, code, cancel_cb, progress_cb)
        # Each reading of the saved member is closed as soon as it is done
        # with (the layout stops after a few points), so the file is shut
        # before it is removed: Windows cannot remove an open file.
        with contextlib.closing(
            _member_blocks(path, info, cancel_cb)
        ) as blocks:
            layout = _point_layout(blocks, bounds, resolution)
        if layout is None:
            return None
        swap, node = layout
        left, bottom, right, top = bounds
        # Points on the grid lines: each pixel is centred on a point, so
        # the grid starts half a cell outside the sheet, one pixel larger.
        shift = resolution / 2.0 if node else 0.0
        origin_left, origin_top = left - shift, top + shift
        width = round((right - left) / resolution) + (1 if node else 0)
        height = round((top - bottom) / resolution) + (1 if node else 0)
        values = np.full((height, width), _NODATA, dtype=np.float32)
        with contextlib.closing(
            _member_blocks(path, info, cancel_cb)
        ) as blocks:
            for block in blocks:
                a, b, z = _block_points(block)
                x, y = (b, a) if swap else (a, b)
                col = np.floor(
                    (x - origin_left) / resolution
                ).astype(np.int64)
                row = np.floor((origin_top - y) / resolution).astype(np.int64)
                keep = ((col >= 0) & (col < width) & (row >= 0)
                        & (row < height) & (z > -100) & (z < 5000))
                values[row[keep], col[keep]] = z[keep]
        if not np.any(values != _NODATA):
            return None
        return values, origin_left, origin_top, resolution
    finally:
        if os.path.isfile(path):
            os.remove(path)


# -------------------------------------------------------------------- sheet

def download_tile_tif(code, out_dir, cancel_cb=None, progress_cb=None):
    """Download one sheet; return a GeoTIFF or None for unsupported data."""
    os.makedirs(out_dir, exist_ok=True)
    url = _BASE.format(code)
    bounds = tile_bbox(code)
    left, bottom, right, top = bounds
    remote = RemoteZipFile(url, cancel_cb=cancel_cb)
    with zipfile.ZipFile(remote) as archive:
        layers = _layers(archive)
        if not layers:
            return None
        years = _survey_years(archive, layers)
        # Finest first; within one resolution the newest survey first.
        layers.sort(key=lambda layer: (
            layer["res"], -years[layer["survey"]], layer["name"]
        ))
        resolution = layers[0]["res"]
        shape = (round((top - bottom) / resolution),
                 round((right - left) / resolution))
        values = np.full(shape, _NODATA, dtype=np.float32)
        errors = []
        for layer in layers:
            gap = values == _NODATA
            if not gap.any():
                break
            if layer["kind"] == "points" and layer["res"] != resolution:
                continue  # A coarse point text is large for a mere fill.
            try:
                if layer["kind"] == "lem":
                    grid = _lem_grid(archive, layer, code, cancel_cb,
                                     progress_cb)
                else:
                    grid = _points_grid(
                        url, archive.getinfo(layer["name"]), layer, bounds,
                        out_dir, code, cancel_cb, progress_cb,
                    )
                if grid is None:
                    continue
                layer_values = _on_base(grid, shape, left, top, resolution)
            except (ValueError, OSError, zlib.error,
                    zipfile.BadZipFile) as error:
                # One unreadable survey should not cost the others.
                errors.append(error)
                continue
            fill = gap & (layer_values != _NODATA)
            values[fill] = layer_values[fill]
    if not np.any(values != _NODATA):
        if errors:
            raise errors[0]
        return None
    return _raster(os.path.join(out_dir, code + ".tif"), left, top,
                   resolution, values)
