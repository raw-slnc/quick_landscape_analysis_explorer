# -*- coding: utf-8 -*-
"""Germany's regional analysis, for the 1 m DGM1 of the states (the sources
in the OPTION of germany.py):
- the same as Japan's: CS Valley and the valley flow, from the basic
  analysis's DEM (japan_regional.py);
- the dominant tree species and the canopy cover loss of DLR Tree Species
  Germany 2022 (dlr_tree_species.py), fetched for the analysis frame;
- with the Bavaria DGM1, the state's forest function map
  (bavaria_forest_functions.py), fetched for the analysis frame;
- the state's orthophoto for the base map (Rhineland-Palatinate DOP20,
  Bavaria DOP40: rlp_orthophoto.py), fetched beside the analysis
  (prefetch) over the preview.
A failure of one is recorded; the others are kept."""

import os

from . import (
    bavaria_forest_functions,
    dlr_tree_species,
    japan_regional,
    rlp_orthophoto,
)


prefetch = rlp_orthophoto.prefetch


def run(folder, info, context=None):
    result = japan_regional.run(folder, info, context)
    if context is not None:
        context.report("Fetching the tree species (DLR)...")
        context.check()
    try:
        from osgeo import gdal

        dataset = gdal.Open(
            os.path.join(info["root"], *info["outputs"]["dem"].split("/"))
        )
        gt = dataset.GetGeoTransform()
        width, height = dataset.RasterXSize, dataset.RasterYSize
        wkt = dataset.GetProjection()
        dataset = None
        layers, record = dlr_tree_species.write(
            folder, info["folder_member"], gt, width, height, wkt
        )
    except Exception as error:  # noqa: BLE001 - recorded; the rest stays
        if not japan_regional._recorded(error, context):
            raise
        result.setdefault("errors", {})["tree_species"] = str(error)
        return _add_orthophoto(result, info)
    # On top of the regional group: outlines and hatching only, so the
    # CS Valley and the valley flow show through; the canopy cover loss
    # first (the two never share a cell).
    result["layers"][0:0] = list(reversed(layers))
    result["tree_species"] = record
    if info.get("source_key") == "by_dgm1":
        _add_forest_functions(result, info, (gt, width, height, wkt), context)
    return _add_orthophoto(result, info)


def _add_forest_functions(result, info, frame, context):
    if context is not None:
        context.report("Fetching the forest function map (Bavaria)...")
        context.check()
    try:
        layers, record = bavaria_forest_functions.write(
            os.path.join(info["root"], *info["folder_member"].split("/")),
            info["folder_member"], *frame,
            check=context.check if context is not None else None,
        )
    except Exception as error:  # noqa: BLE001 - recorded; the rest stays
        if not japan_regional._recorded(error, context):
            raise
        result.setdefault("errors", {})["forest_functions"] = str(error)
        return
    # Above the tree species: the protected areas outline the forest.
    result["layers"][0:0] = layers
    result["forest_functions"] = record


def _add_orthophoto(result, info):
    return rlp_orthophoto.add_to(result, info)
