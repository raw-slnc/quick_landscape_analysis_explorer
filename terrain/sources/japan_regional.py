# -*- coding: utf-8 -*-
"""Japan's regional analysis, for the fine DEMs (the sources in the OPTION
of japan.py):
- with all of them: CS Valley and the valley flow, from the basic
  analysis's DEM (cs_valley.py);
- with the GSI DEM1A 1 m (anywhere in Japan): the Forestry Agency's
  national forest resource mesh over the analysis frame
  (japan_forest_mesh.py);
- with VIRTUAL SHIZUOKA's 0.5 m DTM (Shizuoka): VS's orthophoto for the base
  map (vs_orthophoto.py), fetched beside the analysis (prefetch) over the
  preview.
A failure of one is recorded; the others are kept."""

import os

from . import cs_valley, japan_forest_mesh, vs_orthophoto

prefetch = vs_orthophoto.prefetch


def run(folder, info, context=None):
    result = cs_valley.run(folder, info, context)
    if info.get("source_key") == "gsi:1m":
        _add_forest_mesh(result, folder, info, context)
    return vs_orthophoto.add_to(result, info)


def _add_forest_mesh(result, folder, info, context):
    if context is not None:
        context.report("Fetching the forest resource mesh...")
        context.check()
    try:
        from osgeo import gdal

        dataset = gdal.Open(
            os.path.join(info["root"], *info["outputs"]["dem"].split("/"))
        )
        frame = (
            dataset.GetGeoTransform(), dataset.RasterXSize,
            dataset.RasterYSize, dataset.GetProjection(),
        )
        dataset = None
        layers, record = japan_forest_mesh.write(
            folder, info["folder_member"], *frame,
            check=context.check if context is not None else None,
            report=context.report if context is not None else None,
        )
    except Exception as error:  # noqa: BLE001 - recorded; the rest stays
        if not cs_valley._recorded(error, context):
            raise
        result.setdefault("errors", {})["forest_mesh"] = str(error)
        return
    # On top of the regional group: above the CS Valley and the valley flow.
    result["layers"][0:0] = layers
    result["forest_mesh"] = record
