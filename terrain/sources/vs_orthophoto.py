# -*- coding: utf-8 -*-
"""VIRTUAL SHIZUOKA's orthophoto (drawn under the other layers) of Japan's
regional analysis, with the VS 0.5 m DTM (japan_regional.py), over the
preview (the GeoPDF's area).

VS publishes it as tiles (LP/Ortho in its S3 bucket): GeoTIFFs with a world
file and no CRS (EPSG:6676, plane rectangular VIII), one ZIP each. The
tiles are 400 x 300 m at 20 cm (about 4 to 7 MB), named as the DTM's; in
2022 they are 1000 x 750 m at 25 cm (about 20 to 30 MB) and the same names
mean other places (SCHEMES; as Forestry Operations Lite handles them).
The newest survey is used: going from the newest year back, a tile is taken
only for the part of the preview the newer tiles leave. They are kept in
the tile store with the DEM's (vs_ortho/<year>/<code>.zip) and used again;
laid older first, newer on top, and cut to the preview, fine enough to
print (the long side at most MAX_PX) and never finer than the photo, as the
other countries' orthophotos (rlp_orthophoto.py)."""

import os

from ..vs_lp import BUCKET_URL, TILE_H, TILE_W, _folder_origins

EPSG = 6676
MAX_PX = 5000
YEARS = (2025, 2022, 2021, 2020, 2019)
# The tiling of a year: "A" 400 x 300 m, "B" 1000 x 750 m in a Z curve.
SCHEMES = {2022: "B"}
# No limit on the tiles: a wide preview (A3 at 1:20,000, some 420 tiles of
# 400 x 300 m, about 2 GB) takes long the first time; the Status section
# shows the tiles done and the data received.
STORE_FOLDER = "vs_ortho"
FILE = "orthophoto.tif"
CREDIT = (
    "Orthophoto: Shizuoka Prefecture, VIRTUAL SHIZUOKA ({years}), "
    "CC BY 4.0 (cut to the area, resampled)",
    "オルソ画像：静岡県 VIRTUAL SHIZUOKA（{years}）、CC BY 4.0"
    "（範囲で切り出し、解像度を変更）",
)


def tile_box(code, scheme="A"):
    """A tile's (xmin, ymin, xmax, ymax) in EPSG:6676 in a tiling, or None
    when the code is not one of it."""
    folder = code[2:4]
    block = int(code[4:6])
    cell = int(code[6:8])
    x0, y0 = _folder_origins(folder)
    bx, by = x0 + (block % 10) * 4000, y0 - (block // 10) * 3000
    if scheme == "A":
        left, top = bx + (cell % 10) * TILE_W, by - (cell // 10) * TILE_H
        return left, top - TILE_H, left + TILE_W, top
    t, u = cell // 10, cell % 10
    if not (1 <= t <= 4 and 1 <= u <= 4):
        return None
    row = ((t - 1) // 2) * 2 + (u - 1) // 2
    column = ((t - 1) % 2) * 2 + (u - 1) % 2
    left, top = bx + column * 1000, by - row * 750
    return left, top - 750, left + 1000, top


def _overlaps(a, b):
    return a[2] > b[0] and a[0] < b[2] and a[3] > b[1] and a[1] < b[3]


def candidates(area, scheme):
    """The codes of a tiling whose tiles touch ``area`` (EPSG:6676)."""
    xmin, ymin, xmax, ymax = area
    per_row = 10 if scheme == "A" else 4
    codes = set()
    for c1 in "LMNOP":
        for c2 in "BCDEF":
            folder = c1 + c2
            x0, y0 = _folder_origins(folder)
            if not _overlaps((x0, y0 - 30000, x0 + 40000, y0), area):
                continue
            for block_row in range(10):
                for block_column in range(10):
                    bx = x0 + block_column * 4000
                    by = y0 - block_row * 3000
                    if not _overlaps((bx, by - 3000, bx + 4000, by), area):
                        continue
                    block = block_row * 10 + block_column
                    for row in range(per_row):
                        for column in range(per_row):
                            if scheme == "A":
                                cell = row * 10 + column
                            else:
                                # The Z curve: 2 x 2 quarters, each 2 x 2.
                                quarter = (row // 2) * 2 + column // 2 + 1
                                place = (row % 2) * 2 + column % 2 + 1
                                cell = quarter * 10 + place
                            code = "08{}{:02d}{:02d}".format(
                                folder, block, cell
                            )
                            box = tile_box(code, scheme)
                            if box is not None and _overlaps(box, area):
                                codes.add(code)
    return codes


def _covered(box, area, chosen):
    """Whether the part of ``area`` under ``box`` is all under the tiles
    already chosen (checked at points 10 m apart)."""
    x0, y0 = max(box[0], area[0]), max(box[1], area[1])
    x1, y1 = min(box[2], area[2]), min(box[3], area[3])
    if x1 <= x0 or y1 <= y0:
        return True
    # Only the tiles over this one count (a wide preview chooses hundreds).
    chosen = [b for b in chosen if _overlaps(b, box)]
    if not chosen:
        return False
    step = 10.0
    y = y0 + step / 2.0
    while y < y1:
        x = x0 + step / 2.0
        while x < x1:
            if not any(
                b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in chosen
            ):
                return False
            x += step
        y += step
    return True


def resolve(area, cancelled):
    """[(year, code, box)] to fetch for ``area``, newest year first: each
    tile only where the newer ones leave part of the area."""
    from ..vs_lp import _s3_list_xx

    chosen = []
    for year in YEARS:
        if cancelled():
            return None
        scheme = SCHEMES.get(year, "A")
        codes = candidates(area, scheme)
        blocks = {}
        for code in codes:
            blocks.setdefault((code[2:4], code[4:6]), set()).add(code)
        published = set()
        for (folder, block), batch in sorted(blocks.items()):
            published |= batch & _s3_list_xx(year, folder, block, "Ortho")
        for code in sorted(published):
            box = tile_box(code, scheme)
            if not _covered(box, area, [b for _y, _c, b in chosen]):
                chosen.append((year, code, box))
    return chosen


def _tif_in(zip_path):
    import zipfile

    with zipfile.ZipFile(zip_path) as zipped:
        for name in zipped.namelist():
            if name.lower().endswith((".tif", ".tiff")):
                return name
    raise RuntimeError(
        "No GeoTIFF in the VIRTUAL SHIZUOKA tile {}.".format(
            os.path.basename(zip_path)
        )
    )


def fetch(folder, area, progress, cancelled, kept=None):
    """The orthophoto over ``area`` into ``folder``; its record, or None
    when cancelled. ``kept``: (root, kind) of the tile store, or None."""
    import math

    from osgeo import gdal

    from ...core import dem_store
    from ..remote_zip import Cancelled
    from ..vs_lp import _download
    from .netherlands_nap import _amount, info_member

    gdal.UseExceptions()
    tiles = resolve(area, cancelled)
    if tiles is None:
        return None
    if not tiles:
        raise RuntimeError(
            "VIRTUAL SHIZUOKA has no orthophoto over the preview."
        )
    store = dem_store.TileStore(*kept) if kept else None
    work = os.path.join(folder, "_vs_ortho")
    os.makedirs(work, exist_ok=True)
    state = {"received": 0, "done": 0, "reused": 0}
    total = len(tiles)

    def show(current):
        progress("Orthophoto VIRTUAL SHIZUOKA: {}/{} tiles, {}".format(
            state["done"], total, _amount(state["received"] + current)
        ))

    paths = []
    finest = float("inf")
    show(0)
    for year, code, box in tiles:
        if cancelled():
            return None
        path = store.find(STORE_FOLDER, year, code, ".zip") if store else None
        if path is not None:
            state["reused"] += 1
        else:
            target = store.incoming() if store else work
            download = os.path.join(target, "{}_{}.zip".format(year, code))
            url = "{}/{}/LP/Ortho/08/{}/{}/{}.zip".format(
                BUCKET_URL, year, code[2:4], code[4:6], code
            )
            try:
                _download(
                    url, download, cancel_cb=cancelled,
                    progress_cb=lambda got, _total: show(got),
                )
            except Cancelled:
                return None
            state["received"] += os.path.getsize(download)
            if store:
                try:
                    path = store.keep(STORE_FOLDER, year, code, download,
                                      ext=".zip")
                finally:
                    store.drop_incoming(target)
            else:
                path = download
        state["done"] += 1
        show(0)
        # Placed by its world file when GDAL reads it, else by its code.
        source = "/vsizip/{}/{}".format(path, _tif_in(path))
        dataset = gdal.Open(source)
        placed = dataset.GetGeoTransform(can_return_null=True)
        # 20 cm, but 25 cm in 2022: never finer than the finest photo.
        finest = min(
            finest,
            abs(placed[1]) if placed
            else (box[2] - box[0]) / dataset.RasterXSize,
        )
        dataset = None
        options = {"format": "VRT", "outputSRS": "EPSG:{}".format(EPSG)}
        if not placed:
            options["outputBounds"] = [box[0], box[3], box[2], box[1]]
        paths.append((year, gdal.Translate(
            os.path.join(work, "{}_{}.vrt".format(year, code)), source,
            **options
        )))
    # Older first: the newer ones are laid over them.
    paths.sort(key=lambda item: item[0])
    mosaic = gdal.BuildVRT(
        os.path.join(work, "_mosaic.vrt"), [p for _y, p in paths],
        addAlpha=True,
    )
    paths = None
    x0, y0, x1, y1 = area
    long_m = max(x1 - x0, y1 - y0)
    pixels = min(MAX_PX, int(math.ceil(long_m / min(finest, 1.0))))
    cell = long_m / pixels
    gdal.Translate(
        os.path.join(folder, FILE), mosaic, format="GTiff",
        projWin=[x0, y1, x1, y0],
        width=max(1, int(round((x1 - x0) / cell))),
        height=max(1, int(round((y1 - y0) / cell))),
        resampleAlg="average",
        bandList=[1, 2, 3],
        maskBand=4,
        creationOptions=[
            "COMPRESS=JPEG", "JPEG_QUALITY=85", "PHOTOMETRIC=YCBCR",
            "TILED=YES",
        ],
    )
    mosaic = None
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    years = sorted({year for year, _c, _b in tiles})
    return {
        "member": "{}/{}".format(info_member(folder), FILE),
        "tiles": total,
        "tiles_reused": state["reused"],
        "bytes": state["received"],
        "cell_m": round(cell, 3),
        "years": years,
    }


def prefetch(folder, info, progress, cancelled):
    """The orthophoto over the preview, when the DEM source is VS."""
    from .rlp_orthophoto import box

    if info.get("source_key") != "vs_lp":
        return None
    area = box(info.get("preview_view") or {}, EPSG)
    if area is None:
        return None
    os.makedirs(folder, exist_ok=True)
    try:
        return {"vs_orthophoto": fetch(
            folder, area, progress, cancelled, info.get("tile_store")
        )}
    except Exception as error:  # noqa: BLE001 - recorded; the rest goes on
        return {"vs_orthophoto_error": str(error)}


def add_to(result, info):
    """Put the prefetched orthophoto (or its error) into the result."""
    fetched = info.get("prefetched") or {}
    photo = fetched.get("vs_orthophoto")
    if photo:
        years = ", ".join(str(year) for year in photo["years"])
        credit = tuple(text.format(years=years) for text in CREDIT)
        result["layers"].append({
            "name": ("Orthophoto VIRTUAL SHIZUOKA",
                     "オルソフォト VIRTUAL SHIZUOKA"),
            "member": photo["member"],
            "role": "base_map",
            "visible": False,
            "credit": credit,
        })
        result["orthophoto"] = {
            k: photo.get(k)
            for k in ("tiles", "tiles_reused", "bytes", "cell_m", "years")
        }
        result.setdefault("credits", []).append(credit)
    elif fetched.get("vs_orthophoto_error"):
        result.setdefault("errors", {})["orthophoto"] = fetched[
            "vs_orthophoto_error"
        ]
    return result
