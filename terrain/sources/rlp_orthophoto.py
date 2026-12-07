# -*- coding: utf-8 -*-
"""The German states' orthophotos (drawn under the other layers) of
Germany's regional analysis, over the preview (the GeoPDF's area), from
each state's WMS in ETRS89 / UTM 32N (PHOTOS, by the DEM source):
Rhineland-Palatinate's DOP20 (20 cm, LVermGeo RLP, dl-de/by-2-0) and
Bavaria's DOP40 (40 cm, Bayerische Vermessungsverwaltung, CC BY 4.0). As
the Netherlands' orthophoto (netherlands_nap.py): fine enough to print (the
long side at most MAX_PX) and never finer than the photo."""

import os

from .netherlands_nap import _amount, _download, info_member

EPSG = 25832
MAX_PX = 5000
REQUEST_PX = 2500
FILE = "orthophoto.tif"
PHOTOS = {
    "rlp_dgm1": {
        "wms": (
            "https://geo4.service24.rlp.de/wms/rp_dop20.fcgi?SERVICE=WMS"
            "&VERSION=1.3.0&REQUEST=GetMap&LAYERS=rp_dop20&STYLES="
            "&CRS=EPSG:25832&BBOX={x0},{y0},{x1},{y1}&WIDTH={w}&HEIGHT={h}"
            "&FORMAT=image/jpeg"
        ),
        "cell_m": 0.2,
        "name": "DOP20",
        # The form LVermGeo RLP asks for (as the DGM1: germany.py); the
        # year is the year the data was obtained.
        "credit": (
            "Orthophoto DOP20: ©GeoBasis-DE / LVermGeoRP {year}, "
            "dl-de/by-2-0, www.lvermgeo.rlp.de [Daten bearbeitet]",
            "オルソフォト DOP20：©GeoBasis-DE / LVermGeoRP {year}、"
            "dl-de/by-2-0、www.lvermgeo.rlp.de [Daten bearbeitet]",
        ),
    },
    "by_dgm1": {
        "wms": (
            "https://geoservices.bayern.de/od/wms/dop/v1/dop40?SERVICE=WMS"
            "&VERSION=1.3.0&REQUEST=GetMap&LAYERS=by_dop40c&STYLES="
            "&CRS=EPSG:25832&BBOX={x0},{y0},{x1},{y1}&WIDTH={w}&HEIGHT={h}"
            "&FORMAT=image/jpeg"
        ),
        "cell_m": 0.4,
        "name": "DOP40",
        "credit": (
            "Orthophoto DOP40: Bayerische Vermessungsverwaltung "
            "(geodaten.bayern.de), CC BY 4.0",
            "オルソフォト DOP40：Bayerische Vermessungsverwaltung"
            "（geodaten.bayern.de）、CC BY 4.0",
        ),
    },
    # France: IGN's aerial photos (BD ORTHO, 20 cm, Licence Ouverte 2.0),
    # in Lambert-93.
    "ign_mnt": {
        "wms": (
            "https://data.geopf.fr/wms-r/wms?SERVICE=WMS&VERSION=1.3.0"
            "&REQUEST=GetMap&LAYERS=ORTHOIMAGERY.ORTHOPHOTOS&STYLES="
            "&CRS=EPSG:2154&BBOX={x0},{y0},{x1},{y1}&WIDTH={w}&HEIGHT={h}"
            "&FORMAT=image/jpeg"
        ),
        "epsg": 2154,
        "cell_m": 0.2,
        "name": "BD ORTHO",
        "credit": (
            "Orthophoto BD ORTHO® © IGN, Licence Ouverte 2.0 (Etalab)",
            "オルソフォト BD ORTHO® © IGN、Licence Ouverte 2.0（Etalab）",
        ),
    },
}


# A tile cut off by the service (the connection closed part way) is fetched
# again, a few times, after a pause.
RETRIES = 3
RETRY_PAUSE_S = 3.0


def _download_retrying(url, path, cancelled, on_bytes):
    """_download, again when the transfer breaks off."""
    import http.client
    import time
    import urllib.error

    for attempt in range(RETRIES + 1):
        try:
            return _download(url, path, cancelled, on_bytes)
        except (
            http.client.IncompleteRead,
            http.client.RemoteDisconnected,
            ConnectionError,
            TimeoutError,
            urllib.error.URLError,
        ):
            if attempt == RETRIES or cancelled():
                raise
            time.sleep(RETRY_PAUSE_S * (attempt + 1))
    return False, ""


def box(view, epsg=EPSG):
    """The preview's area in ``epsg`` (EPSG:25832 by default), or None."""
    from osgeo import ogr, osr

    extent = view.get("extent")
    if not extent or not view.get("crs_wkt"):
        return None
    source = osr.SpatialReference()
    source.ImportFromWkt(view["crs_wkt"])
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target = osr.SpatialReference()
    target.ImportFromEPSG(epsg)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    xmin, ymin, xmax, ymax = (float(value) for value in extent)
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax),
                 (xmin, ymin)):
        ring.AddPoint_2D(x, y)
    area = ogr.Geometry(ogr.wkbPolygon)
    area.AddGeometry(ring)
    area.Segmentize(max(xmax - xmin, ymax - ymin) / 20.0)
    area.AssignSpatialReference(source)
    if area.TransformTo(target) != 0:
        return None
    x0, x1, y0, y1 = area.GetEnvelope()
    return x0, y0, x1, y1


def fetch(source_key, folder, area, progress, cancelled):
    """The orthophoto of the state of ``source_key`` over ``area`` into
    ``folder``; its record, or None when cancelled."""
    import math

    from osgeo import gdal

    gdal.UseExceptions()
    photo = PHOTOS[source_key]
    epsg = photo.get("epsg", EPSG)
    x0, y0, x1, y1 = area
    long_m = max(x1 - x0, y1 - y0)
    pixels = min(MAX_PX, int(math.ceil(long_m / photo["cell_m"])))
    cell = long_m / pixels
    width = max(1, int(round((x1 - x0) / cell)))
    height = max(1, int(round((y1 - y0) / cell)))
    columns = int(math.ceil(width / float(REQUEST_PX)))
    rows = int(math.ceil(height / float(REQUEST_PX)))
    total = columns * rows
    parts = []
    state = {"received": 0, "done": 0}

    def show(current):
        done = state["done"]
        expected = (
            "?" if done == 0 else _amount(state["received"] / done * total)
        )
        progress("Orthophoto: {}/{} tiles, {} / {}".format(
            done, total, _amount(state["received"] + current), expected
        ))

    show(0)
    for row in range(rows):
        for column in range(columns):
            if cancelled():
                return None
            px0 = column * REQUEST_PX
            px1 = min(width, (column + 1) * REQUEST_PX)
            py0, py1 = row * REQUEST_PX, min(height, (row + 1) * REQUEST_PX)
            bx0, bx1 = x0 + px0 * cell, x0 + px1 * cell
            by1, by0 = y1 - py0 * cell, y1 - py1 * cell
            url = photo["wms"].format(
                x0=bx0, y0=by0, x1=bx1, y1=by1, w=px1 - px0, h=py1 - py0
            )
            path = os.path.join(folder, "_ortho_{}_{}.jpg".format(row, column))
            finished, kind = _download_retrying(
                url, path, cancelled, lambda got, _total: show(got)
            )
            if not finished:
                return None
            if "image" not in kind:
                raise RuntimeError(
                    "The {} service did not send an image.".format(
                        photo["name"]
                    )
                )
            state["received"] += os.path.getsize(path)
            state["done"] += 1
            show(0)
            parts.append(gdal.Translate(
                path + ".vrt", path, format="VRT",
                outputSRS="EPSG:{}".format(epsg),
                outputBounds=[bx0, by1, bx1, by0],
            ))
    mosaic = gdal.BuildVRT(os.path.join(folder, "_ortho.vrt"), parts)
    parts = None
    gdal.Translate(
        os.path.join(folder, FILE), mosaic, format="GTiff",
        creationOptions=[
            "COMPRESS=JPEG", "JPEG_QUALITY=85", "PHOTOMETRIC=YCBCR",
            "TILED=YES",
        ],
    )
    mosaic = None
    for name in os.listdir(folder):
        if name.startswith("_ortho"):
            os.remove(os.path.join(folder, name))
    return {
        "member": "{}/{}".format(info_member(folder), FILE),
        "tiles": total,
        "bytes": state["received"],
        "cell_m": round(cell, 3),
        "source_key": source_key,
    }


def layer(photo):
    """The orthophoto layer of the manifest for a fetched photo."""
    import datetime

    spec = PHOTOS[photo["source_key"]]
    year = datetime.date.today().year
    credit = tuple(text.format(year=year) for text in spec["credit"])
    return {
        "name": ("Orthophoto {}".format(spec["name"]),
                 "オルソフォト {}".format(spec["name"])),
        "member": photo["member"],
        "role": "base_map",
        "visible": False,
        "credit": credit,
    }, credit


def prefetch(folder, info, progress, cancelled):
    """A route's prefetch: the orthophoto of the DEM source chosen over the
    preview, when there is one for it."""
    source_key = info.get("source_key")
    if source_key not in PHOTOS:
        return None
    area = box(
        info.get("preview_view") or {}, PHOTOS[source_key].get("epsg", EPSG)
    )
    if area is None:
        return None
    os.makedirs(folder, exist_ok=True)
    try:
        return {"orthophoto": fetch(source_key, folder, area, progress,
                                    cancelled)}
    except Exception as error:  # noqa: BLE001 - recorded; the rest goes on
        return {"orthophoto_error": str(error)}


def add_to(result, info):
    """Put the prefetched orthophoto (or its error) into a route's
    result."""
    fetched = info.get("prefetched") or {}
    photo = fetched.get("orthophoto")
    if photo:
        item, credit = layer(photo)
        # Not one of the maps: drawn under them, like a base map.
        result["layers"].append(item)
        result["orthophoto"] = {
            k: photo.get(k) for k in ("tiles", "bytes", "cell_m")
        }
        result.setdefault("credits", []).append(credit)
    elif fetched.get("orthophoto_error"):
        result.setdefault("errors", {})["orthophoto"] = fetched[
            "orthophoto_error"
        ]
    return result
