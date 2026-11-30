# -*- coding: utf-8 -*-
"""Build the Nagano DEM preview meshes and tile indexes from the entries
in the published ZIPs.

Only ZIP central directories are read over HTTP Range, one ZIP at a time
with a pause between them: the service refuses (HTTP 403) for a while
after many requests in a row (2026-11-30). On a 403 the scan stops and
keeps what it has read; rerunning reads only the ZIPs not yet read.

The Sabo ZIPs are taken from the dataset's resource list on the CKAN API
(the older XLSX index left three of them out: Omachi, Hakuba, Otari R3_1).
The Rinmu ZIPs are nagano_rinmu.ZIP_URLS.

Written into the plugin (terrain/data/), only when every ZIP of a source
was read:
  coverage/<source>.json/.mask        the mesh (tiles that exist)
  nagano_sabo_tile_zips.json          {"tiles": {code: [url, ...]},
                                       "names": {url: resource name}}
  nagano_rinmu_tile_zips.json         {"tiles": {code: [[url, member]]}}
A Sabo tile cut by municipal borders is in several ZIPs, a part in each:
the loader reads them all.

Run from the folder holding the plugin:
    python3 -m quick_landscape_analysis_explorer.tools.build_nagano_coverage \
        /path/to/nagano_inventory.json
"""

import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile

from ..terrain import coverage, nagano_rinmu, nagano_sabo
from ..terrain.remote_zip import RemoteZipFile

_SABO_NAME = re.compile(r"^([A-Z][0-9]-[a-z][0-9])\.tif$", re.I)
_RINMU_NAME = re.compile(r"^([0-9]{2}[A-Z]{2}[0-9]{4})_20[0-9]{2}\.tif$", re.I)
_SABO_PACKAGE = (
    "https://www.geospatial.jp/ckan/api/3/action/package_show"
    "?id=r3-4-50cmdem"
)
_PAUSE_SECONDS = 3.0
_ROOT = os.path.dirname(os.path.dirname(__file__))
_DATA = os.path.join(_ROOT, "terrain", "data")


class Refused(Exception):
    """The service answered 403: stop and try again later."""


def _sabo_resources():
    """[(url, name), ...] of the Sabo dataset's ZIPs (one API request)."""
    request = urllib.request.Request(
        _SABO_PACKAGE, headers={"User-Agent": "QGIS plugin"}
    )
    # A fixed https address (the CKAN API).
    with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
        package = json.load(response)["result"]
    return [
        (resource["url"], resource.get("name") or os.path.basename(
            resource["url"]))
        for resource in package["resources"]
        if (resource.get("format") or "").upper() == "ZIP"
    ]


def _scan(url):
    """The .tif file names in one ZIP. Raises Refused on a 403."""
    try:
        with zipfile.ZipFile(RemoteZipFile(url)) as archive:
            return sorted(
                os.path.basename(name)
                for name in archive.namelist()
                if name.lower().endswith(".tif")
            )
    except urllib.error.HTTPError as error:
        if error.code == 403:
            raise Refused(url) from error
        raise


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _save(path, inventory):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".part", "w", encoding="utf-8") as handle:
        json.dump(inventory, handle, ensure_ascii=False)
    os.replace(path + ".part", path)


def _write_json(name, value):
    path = os.path.join(_DATA, name)
    with open(path + ".part", "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".part", path)
    return path


def _cell(kind, code):
    module = nagano_sabo if kind == "nagano_sabo" else nagano_rinmu
    xmin, _ymin, _xmax, ymax = module.tile_bbox(code)
    grid = coverage.GRIDS[kind]
    col = round((xmin - grid["origin"][0]) / grid["cell_w"])
    row = round((grid["origin"][1] - ymax) / grid["cell_h"])
    if (abs(xmin - (grid["origin"][0] + col * grid["cell_w"])) >= 0.01
            or abs(ymax - (grid["origin"][1] - row * grid["cell_h"])) >= 0.01):
        raise ValueError("Tile {} is off the coverage grid".format(code))
    return col, row


def build(inventory_path):
    inventory = _load(inventory_path)
    if "sabo_resources" not in inventory:
        inventory["sabo_resources"] = _sabo_resources()
        _save(inventory_path, inventory)
    sabo = [tuple(item) for item in inventory["sabo_resources"]]
    rinmu = [(url, os.path.basename(url)) for url in nagano_rinmu.ZIP_URLS]
    entries = inventory.setdefault("entries", {})

    pending = [url for url, _name in sabo + rinmu if url not in entries]
    print("{} ZIPs, {} to read".format(len(sabo) + len(rinmu), len(pending)))
    for number, url in enumerate(pending, start=1):
        if number > 1:
            time.sleep(_PAUSE_SECONDS)
        try:
            entries[url] = _scan(url)
        except Refused:
            _save(inventory_path, inventory)
            print("HTTP 403 at {}/{}: stopped; run again later.".format(
                number, len(pending)))
            return False
        except Exception as error:  # noqa: BLE001 - recorded, retried later
            print("  failed: {} ({}: {})".format(
                url, type(error).__name__, error))
            continue
        _save(inventory_path, inventory)
        print("  {}/{} {} tiles".format(
            number, len(pending), len(entries[url])
        ), flush=True)

    today = datetime.date.today().isoformat()
    done = True
    for kind, zips, pattern in (
        ("nagano_sabo", sabo, _SABO_NAME),
        ("nagano_rinmu", rinmu, _RINMU_NAME),
    ):
        missing = [url for url, _name in zips if url not in entries]
        if missing:
            print("{}: {} ZIPs unread; nothing written".format(
                kind, len(missing)))
            done = False
            continue
        tiles = {}
        for url, _name in zips:
            for member in entries[url]:
                match = pattern.match(member)
                if not match:
                    continue
                code = match.group(1)
                if kind == "nagano_sabo":
                    tiles.setdefault(code, []).append(url)
                else:
                    tiles.setdefault(code, []).append([url, member])
        if not tiles:
            raise ValueError("No published tiles found for " + kind)
        index = {"date": today, "source": "ZIP central directories",
                 "tiles": dict(sorted(tiles.items()))}
        if kind == "nagano_sabo":
            index["names"] = {url: name for url, name in zips}
        path = _write_json(kind + "_tile_zips.json", index)
        cells = {_cell(kind, code) for code in tiles}
        grid = coverage.Coverage.from_cells(kind, cells, today, len(tiles))
        mesh = coverage.save(grid, os.path.join(_DATA, "coverage"))
        split = sum(1 for urls in tiles.values() if len(urls) > 1)
        print("{}: {} tiles ({} in more than one ZIP), {}, {}".format(
            kind, len(tiles), split, path, mesh))
    return done


if __name__ == "__main__":
    build(sys.argv[1])
