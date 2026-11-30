# -*- coding: utf-8 -*-
"""長野県 砂防課 R3-4 0.5mメッシュDEM ユーティリティ（テスト実装、未検証部分あり）。

データ配布元:
    https://www.geospatial.jp/ckan/dataset/r3-4-50cmdem
    （長野県建設部砂防課、令和3〜7年度航空レーザ測量成果、0.5mメッシュGeoTIFF、EPSG:6676）

配布は市町村単位のzip（1タイル=3000m(東西)×2500m(南北)のGeoTIFFを内包、
1zipあたり十〜数十タイル）。Virtual Shizuoka（vs_lp.py）と違い1タイル=1zipでは
ないため、zip全体をダウンロードせず central directory のみを HTTP Range で読み、
必要な1タイルの圧縮バイト列だけを取得する（terrain/remote_zip.py、地域非依存の共通部品）。

タイルコード体系（EPSG:6676、平面直角第8系）:
    "{行英字}{行数字}-{列英字}{列数字}"  例: "D8-d3"
    行英字は大文字A-Z(=0-25)、列英字は小文字a-z(=0-25)。英字10刻み+数字1刻みの
    入れ子構造（行英字番号×10+行数字 = 行インデックス、列側も同様）。

    行(北方向, Northing)  : Northing_top = 115000 - 行インデックス × 2500
    列(東方向, Easting)   : Easting_left = -108000 + 列インデックス × 3000
    タイルサイズ: 3000m(東西) × 2500m(南北)

    2026-09-23、以下3点の実データ突合で検証済み（いずれも完全一致）:
      D8-d3 / D8-d4 / D9-d3  (佐久穂町, R4撮影)
      E8-b1                  (木曽町,   R3/R7撮影)
      D1-c2                  (松本市,   R3撮影)
    異なる市町村・撮影年度にまたがって一致したため、県全域で絶対座標ベースの
    共通格子である可能性が高いが、全県・全撮影年度での網羅検証はしていない。

タイル→zip URL の対応（どのzipにどのタイルが入っているか）:
  `data/nagano_sabo_tile_zips.json` … 公開zipの central directory を全件読んで
  作る正確な索引（tools/build_nagano_coverage.py、網目と同じ読み取り結果）。
  市町村の境で切られたタイルは複数のzipに部分ずつ入っているので、索引に
  載ったzipをすべて読み、見つかった部分を重ねる。
  `data/nagano_sabo_dem_index.json` … 旧索引（`_r3r7-.xlsx`「内包図郭」列 ×
  CKANリソース一覧、1287タイル・77市町村）。網羅していない（2026-09-23、
  佐久穂町でzip内63タイルに対し索引28タイル）。新しい索引が無いときだけ使う。

  以前は旧索引に無いタイルを「近そうな市町村から順に」全zipまで探していたが、
  2026-11-30に廃止した。最悪86件のzipを確認しに行き、見つかった最初の部分
  だけで止まり（他の市町村の部分は取らない）、さらに通信エラー（HTTP 403）を
  「無い」と取り違えて全件を確認しに行っていた。

【未実装・既知の制約】
- 森林簿側と違い DSM は提供されていない。
- タイル→URL索引はXLSXからの静的生成であり、データセット側の更新に追従しない
  （元データが更新された場合は data/nagano_sabo_dem_index.json の再生成が必要）。
- ネットワーク経由の部分取得（Range非対応サーバへのフォールバック等）は
  最小限の実装。長時間の大量タイル取得のキャンセル動線は未実装。
"""

import json
import os

from .remote_zip import Cancelled, fetch_entry_bytes

ROW_STEP = 2500  # 北方向, m/インデックス
COL_STEP = 3000  # 東方向, m/インデックス
BASE_NORTHING = 115000  # 行インデックス0の北端 (EPSG:6676)
BASE_EASTING = -108000  # 列インデックス0の西端 (EPSG:6676)

_INDEX_PATH = os.path.join(
    os.path.dirname(__file__), "data", "nagano_sabo_dem_index.json"
)
_TILE_ZIPS_PATH = os.path.join(
    os.path.dirname(__file__), "data", "nagano_sabo_tile_zips.json"
)
_index_cache = None
_tile_zips_cache = None


def _load_index():
    global _index_cache
    if _index_cache is None:
        with open(_INDEX_PATH, encoding="utf-8") as f:
            _index_cache = json.load(f)
    return _index_cache


def _load_tile_zips():
    """The inventory of the published zips ({"tiles": {code: [url, ...]},
    "names": {url: name}}), or None while it has not been built."""
    global _tile_zips_cache
    if _tile_zips_cache is None:
        try:
            with open(_TILE_ZIPS_PATH, encoding="utf-8") as f:
                _tile_zips_cache = json.load(f)
        except OSError:
            return None
    return _tile_zips_cache


def tile_zips(code: str):
    """[(label, url), ...]: every zip holding a part of the tile.

    From the inventory of the zips when it is there, else from the older
    index (its municipalities' zips only: no search beyond them)."""
    inventory = _load_tile_zips()
    if inventory is not None:
        names = inventory.get("names", {})
        return [
            (names.get(url, os.path.basename(url)), url)
            for url in inventory["tiles"].get(code, [])
        ]
    index = _load_index()
    return [
        (city, url)
        for city in index["tile_to_cities"].get(code, [])
        for url in index["city_to_urls"].get(city, [])
    ]


# ── タイルコード ⇔ 座標 ──────────────────────────────────────────────


def _row_index(code_row: str) -> int:
    letter, digit = code_row[0], int(code_row[1:])
    return (ord(letter) - ord("A")) * 10 + digit


def _col_index(code_col: str) -> int:
    letter, digit = code_col[0], int(code_col[1:])
    return (ord(letter) - ord("a")) * 10 + digit


def _row_code(row_idx: int) -> str:
    letter = chr(ord("A") + row_idx // 10)
    return f"{letter}{row_idx % 10}"


def _col_code(col_idx: int) -> str:
    letter = chr(ord("a") + col_idx // 10)
    return f"{letter}{col_idx % 10}"


def tile_bbox(code: str):
    """タイルコード（例 "D8-d3"）→ (xmin, ymin, xmax, ymax) EPSG:6676"""
    row_part, col_part = code.split("-")
    row_idx = _row_index(row_part)
    col_idx = _col_index(col_part)
    north = BASE_NORTHING - row_idx * ROW_STEP
    west = BASE_EASTING + col_idx * COL_STEP
    return west, north - ROW_STEP, west + COL_STEP, north


def tiles_for_extent(xmin: float, ymin: float, xmax: float, ymax: float):
    """EPSG:6676 bbox に重なるタイルコードのリストを返す。"""
    row_lo = int((BASE_NORTHING - ymax) // ROW_STEP)
    row_hi = int((BASE_NORTHING - ymin) // ROW_STEP)
    col_lo = int((xmin - BASE_EASTING) // COL_STEP)
    col_hi = int((xmax - BASE_EASTING) // COL_STEP)
    codes = []
    for row_idx in range(max(row_lo, 0), min(row_hi, 259) + 1):
        for col_idx in range(max(col_lo, 0), min(col_hi, 259) + 1):
            codes.append(f"{_row_code(row_idx)}-{_col_code(col_idx)}")
    return codes


# ── 市町村境界タイルの合成 ────────────────────────────────────────────


def _raster_valid_fraction(path):
    try:
        from osgeo import gdal
        import numpy as np

        ds = gdal.Open(path)
        if ds is None:
            return 0.0
        band = ds.GetRasterBand(1)
        arr = band.ReadAsArray()
        nodata = band.GetNoDataValue()
        ds = None
        valid = np.isfinite(arr)
        if nodata is not None:
            valid &= arr != nodata
        return float(valid.mean())
    except Exception:
        return 1.0


def _merge_tile_parts(part_paths, out_path):
    if len(part_paths) == 1:
        os.replace(part_paths[0], out_path)
        return

    from osgeo import gdal
    import numpy as np

    base = gdal.Open(part_paths[0])
    if base is None:
        raise RuntimeError(f"Could not open tile part: {part_paths[0]}")
    gt = base.GetGeoTransform()
    proj = base.GetProjection()
    cols = base.RasterXSize
    rows = base.RasterYSize
    band = base.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    if nodata is None:
        nodata = -9999.0
    merged = band.ReadAsArray().astype(np.float32)
    base = None

    def _valid(arr):
        return np.isfinite(arr) & (arr != nodata)

    merged_valid = _valid(merged)
    for path in part_paths[1:]:
        ds = gdal.Open(path)
        if ds is None:
            continue
        if ds.RasterXSize != cols or ds.RasterYSize != rows:
            ds = None
            continue
        arr = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)
        ds = None
        fill = (~merged_valid) & _valid(arr)
        merged[fill] = arr[fill]
        merged_valid |= fill

    merged[~merged_valid] = nodata
    tmp_path = out_path + ".tmp"
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(
        tmp_path,
        cols,
        rows,
        1,
        gdal.GDT_Float32,
        options=["COMPRESS=LZW", "TILED=YES"],
    )
    ds.SetGeoTransform(gt)
    ds.SetProjection(proj)
    out_band = ds.GetRasterBand(1)
    out_band.SetNoDataValue(nodata)
    out_band.WriteArray(merged)
    out_band.FlushCache()
    ds.FlushCache()
    ds = None
    os.replace(tmp_path, out_path)


# ── タイル取得（キャッシュ付き） ──────────────────────────────────────


def download_tile_tif(
    code: str, out_dir: str, cancel_cb=None, progress_cb=None
):
    """タイルコードに対応するGeoTIFFを取得しローカルパスを返す。

    索引（tile_zips）に載ったzipだけを読み、見つかった部分をすべて重ねる
    （市町村の境で切られたタイルは複数のzipに部分ずつ入っている）。索引に
    無いタイル、どのzipにも無かったタイルは None。キャンセル時も None。

    通信エラー（HTTP 403 など）と壊れたzipは None にせず例外のまま送出する。
    「無い」と取り違えると、拒否されている間も次のzipを確認しに行くため。

    progress_cb(phase, label, detail) で段階を通知する:
        phase="checking"    detail=zip_url                zipの目次を確認中
        phase="downloading" detail=(downloaded, total)バイト  実データ取得中
    「確認中」（数KB程度）と「取得中」（タイル1枚分、数十〜百MB超）は
    体感速度への影響が大きく異なるため、呼び出し側で表示を出し分けられる。"""
    os.makedirs(out_dir, exist_ok=True)
    tif_cache = os.path.join(out_dir, f"{code}.tif")
    sources_cache = os.path.join(out_dir, f"{code}.sources.json")

    zips = tile_zips(code)
    if os.path.isfile(tif_cache) and (
        len(zips) <= 1 or os.path.isfile(sources_cache)
    ):
        return tif_cache
    if not zips:
        return None

    part_paths = []
    used_sources = []
    try:
        for label, url in zips:
            if cancel_cb and cancel_cb():
                return None

            def _relay(phase, info, _label=label):
                if progress_cb:
                    detail = (
                        (info[1], info[2]) if phase == "downloading" else info
                    )
                    progress_cb(phase, _label, detail)

            try:
                data = fetch_entry_bytes(
                    url,
                    f"{code}.tif",
                    progress_cb=_relay,
                    cancel_cb=cancel_cb,
                    raise_errors=True,
                )
            except Cancelled:
                return None
            if data is None:
                continue  # Not in this zip (an index older than the zip).
            part_path = os.path.join(
                out_dir, f".{code}.part{len(part_paths)}.tif"
            )
            with open(part_path, "wb") as fh:
                fh.write(data)
            part_paths.append(part_path)
            used_sources.append({"zip": label, "url": url})
        if not part_paths:
            return None
        _merge_tile_parts(part_paths, tif_cache)
        with open(sources_cache, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "code": code,
                    "sources": used_sources,
                    "valid_fraction": _raster_valid_fraction(tif_cache),
                },
                fh,
                ensure_ascii=False,
                indent=2,
            )
        return tif_cache
    finally:
        for part_path in part_paths:
            try:
                if os.path.exists(part_path):
                    os.remove(part_path)
            except OSError:
                pass
