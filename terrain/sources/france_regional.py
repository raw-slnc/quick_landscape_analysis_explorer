# -*- coding: utf-8 -*-
"""France's regional analysis, for IGN LiDAR HD (the source in the OPTION
of france.py):
- the same as Japan's: CS Valley and the valley flow, from the basic
  analysis's DEM (japan_regional.py);
- reference data from IGN's Géoplateforme over the analysis frame
  (france_forest.py): BD Forêt v2, the ONF public forests and forest
  compartments;
- IGN's orthophoto (BD ORTHO) for the base map (rlp_orthophoto.py),
  fetched beside the analysis (prefetch) over the preview.
A failure of one is recorded; the others are kept."""

import os

from . import france_forest, japan_regional, rlp_orthophoto

prefetch = rlp_orthophoto.prefetch


def run(folder, info, context=None):
    result = japan_regional.run(folder, info, context)
    if context is not None:
        context.report("Fetching the forest data (IGN, ONF)...")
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
        layers, record = france_forest.write(
            folder, info["folder_member"], *frame,
            check=context.check if context is not None else None,
        )
    except Exception as error:  # noqa: BLE001 - recorded; the rest stays
        if not japan_regional._recorded(error, context):
            raise
        result.setdefault("errors", {})["france_forest"] = str(error)
        return rlp_orthophoto.add_to(result, info)
    # On top of the regional group (outlines and hatching only).
    result["layers"][0:0] = layers
    result["france_forest"] = record
    return rlp_orthophoto.add_to(result, info)
