# -*- coding: utf-8 -*-
"""France's reference data for its regional analysis, from IGN's
Géoplateforme WFS (GeoJSON, Lambert-93), over the analysis frame, as
published (whole polygons, not cut or merged):
- BD Forêt v2 (IGN, 2006-2019): the forest types;
- ONF public forests (state forests, and the other public forests, each
  its own layer) and ONF forest compartments: shown one at a time in
  analysis management (they share the role "onf_public").
Licence Ouverte 2.0 (Etalab) for all three.

The default style takes the publisher's colours (the services' legends)
for the outline and a hatching of each class, not a fill, so the terrain
under it stays readable. It is an ordinary QGIS style: the user may change
it; the legend PDF shows this default.
"""

import json
import os

WFS = "https://data.geopf.fr/wfs/ows"
EPSG = 2154
PAGE = 1000
_USER_AGENT = "Quick Landscape Analysis Explorer (QGIS plugin)"

BD_FORET = "LANDCOVER.FORESTINVENTORY.V2:formation_vegetale"
ONF_FORESTS = "ONF.FORETS_PUBLIQUES:ONF_FORETS_PUBLIQUES"
ONF_PARCELS = "ONF.PARCELLES_FORESTIERES:ONF_PARCELLES_FORESTIERES"

# BD Forêt v2: (forest type as published, colour of IGN's legend).
FOREST_TYPES = (
    ("Forêt fermée sans couvert arboré", "#e5c45d"),
    ("Forêt fermée de feuillus purs en îlots", "#008c4d"),
    ("Forêt fermée de chênes décidus purs", "#004d2e"),
    ("Forêt fermée de chênes sempervirents purs", "#668040"),
    ("Forêt fermée de hêtre pur", "#00ff80"),
    ("Forêt fermée de châtaignier pur", "#40ff1c"),
    ("Forêt fermée de robinier pur", "#915633"),
    ("Forêt fermée d'un autre feuillu pur", "#afca59"),
    ("Forêt fermée à mélange de feuillus", "#00d92f"),
    ("Forêt fermée de conifères purs en îlots", "#8080ff"),
    ("Forêt fermée de pin maritime pur", "#bf26ff"),
    ("Forêt fermée de pin sylvestre pur", "#9926ff"),
    ("Forêt fermée de pin laricio ou pin noir pur", "#4d33ff"),
    ("Forêt fermée de pin d'Alep pur", "#ff1aff"),
    ("Forêt fermée de pin à crochets ou pin cembro pur", "#734de6"),
    ("Forêt fermée d'un autre pin pur", "#a666ff"),
    ("Forêt fermée à mélange de pins purs", "#d999ff"),
    ("Forêt fermée de sapin ou épicéa", "#1ae6e6"),
    ("Forêt fermée de mélèze pur", "#4d80ff"),
    ("Forêt fermée de douglas pur", "#3399ff"),
    ("Forêt fermée à mélange d'autres conifères", "#00929f"),
    ("Forêt fermée d'un autre conifère pur autre que pin", "#59ffff"),
    ("Forêt fermée à mélange de conifères", "#404dff"),
    ("Forêt fermée à mélange de feuillus prépondérants et conifères",
     "#ff6633"),
    ("Forêt fermée à mélange de conifères prépondérants et feuillus",
     "#ff4033"),
    ("Forêt ouverte sans couvert arboré", "#b3b3b3"),
    ("Forêt ouverte de feuillus purs", "#ccffbf"),
    ("Forêt ouverte de conifères purs", "#99b3cc"),
    ("Forêt ouverte à mélange de feuillus et conifères", "#ffd138"),
    ("Peupleraie", "#ffff00"),
    ("Lande", "#ffe6bf"),
    ("Formation herbacée", "#fff9a5"),
)
# The forest types in Japanese, for the legend in the Japanese window (the
# English window keeps IGN's French): "French / Japanese" labels
# (dialog.py: _label_in_language). Fermée: closed (crown cover 40% and
# more), ouverte: open (10 to 40%).
FOREST_TYPES_JA = {
    "Forêt fermée sans couvert arboré": "閉鎖林：樹木の被覆なし",
    "Forêt fermée de feuillus purs en îlots": "閉鎖林：広葉樹の純林（小団地）",
    "Forêt fermée de chênes décidus purs": "閉鎖林：落葉性ナラ類の純林",
    "Forêt fermée de chênes sempervirents purs": "閉鎖林：常緑性ナラ類の純林",
    "Forêt fermée de hêtre pur": "閉鎖林：ブナの純林",
    "Forêt fermée de châtaignier pur": "閉鎖林：クリの純林",
    "Forêt fermée de robinier pur": "閉鎖林：ニセアカシアの純林",
    "Forêt fermée d'un autre feuillu pur": "閉鎖林：その他広葉樹の純林",
    "Forêt fermée à mélange de feuillus": "閉鎖林：広葉樹の混交林",
    "Forêt fermée de conifères purs en îlots": "閉鎖林：針葉樹の純林（小団地）",
    "Forêt fermée de pin maritime pur": "閉鎖林：フランスカイガンショウの純林",
    "Forêt fermée de pin sylvestre pur": "閉鎖林：ヨーロッパアカマツの純林",
    "Forêt fermée de pin laricio ou pin noir pur":
        "閉鎖林：コルシカマツまたはヨーロッパクロマツの純林",
    "Forêt fermée de pin d'Alep pur": "閉鎖林：アレッポマツの純林",
    "Forêt fermée de pin à crochets ou pin cembro pur":
        "閉鎖林：モンタナマツ（ウンキナタ）またはスイスマツの純林",
    "Forêt fermée d'un autre pin pur": "閉鎖林：その他マツの純林",
    "Forêt fermée à mélange de pins purs": "閉鎖林：マツ類の混交林",
    "Forêt fermée de sapin ou épicéa": "閉鎖林：モミまたはトウヒ",
    "Forêt fermée de mélèze pur": "閉鎖林：カラマツの純林",
    "Forêt fermée de douglas pur": "閉鎖林：ダグラスファーの純林",
    "Forêt fermée à mélange d'autres conifères": "閉鎖林：その他針葉樹の混交林",
    "Forêt fermée d'un autre conifère pur autre que pin":
        "閉鎖林：マツ以外のその他針葉樹の純林",
    "Forêt fermée à mélange de conifères": "閉鎖林：針葉樹の混交林",
    "Forêt fermée à mélange de feuillus prépondérants et conifères":
        "閉鎖林：広葉樹が主の針広混交林",
    "Forêt fermée à mélange de conifères prépondérants et feuillus":
        "閉鎖林：針葉樹が主の針広混交林",
    "Forêt ouverte sans couvert arboré": "疎林：樹木の被覆なし",
    "Forêt ouverte de feuillus purs": "疎林：広葉樹の純林",
    "Forêt ouverte de conifères purs": "疎林：針葉樹の純林",
    "Forêt ouverte à mélange de feuillus et conifères": "疎林：針広混交林",
    "Peupleraie": "ポプラ植林地",
    "Lande": "荒れ地（ヒース）",
    "Formation herbacée": "草地",
}
_CONIFER_WORDS = ("conif", "pin", "sapin", "épicéa", "mélèze", "douglas")
ONF_COLORS = {"OUI": "#83bca9", "NON": "#c5b3a8"}
PARCEL_COLOR = "#000000"

# The publisher's colours are for fills: the palest hardly show as an
# outline and a hatching, so those are drawn DARKEN darker (the legend
# gives both colours).
PALE_LUMINANCE = 0.8
DARKEN = 0.15

OUTLINE_MM = 0.2
HATCH_MM = 0.15
HATCH_SPACING_MM = 2.0
CONIFER_ANGLE = 45.0
BROADLEAF_ANGLE = 135.0

CREDIT_BD_FORET = (
    "BD Forêt® v2 © IGN, Licence Ouverte 2.0 (Etalab), cut to the area",
    "BD Forêt® v2 © IGN、Licence Ouverte 2.0（Etalab）、範囲で切り出し",
)
CREDIT_ONF = (
    "Forêts publiques, parcelles forestières © ONF, Licence Ouverte 2.0 "
    "(Etalab), cut to the area",
    "Forêts publiques・parcelles forestières © ONF、Licence Ouverte 2.0"
    "（Etalab）、範囲で切り出し",
)


def _normal(text):
    """The published type name in one spelling (the service writes some
    apostrophes as the Windows code page's)."""
    return (text or "").replace("\x92", "'").replace("’", "'").strip()


def drawn(color):
    """The colour drawn for a published colour: the palest DARKEN
    darker."""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    if (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0 < PALE_LUMINANCE:
        return color
    return "#{:02x}{:02x}{:02x}".format(
        *(int(round(v * (1.0 - DARKEN))) for v in (r, g, b))
    )


def _angle(name):
    lower = name.lower()
    return (
        CONIFER_ANGLE if any(word in lower for word in _CONIFER_WORDS)
        else BROADLEAF_ANGLE
    )


def _frame(gt, width, height, wkt):
    """The analysis frame in Lambert-93 (densified edges)."""
    from .bavaria_forest_functions import _frame as frame_in

    return frame_in(gt, width, height, wkt, EPSG)


def _query(type_name, frame, check=None):
    """The features of one WFS layer over the frame (GeoJSON dicts), page
    by page."""
    import urllib.parse
    import urllib.request

    features = []
    start = 0
    while True:
        if check is not None:
            check()
        params = urllib.parse.urlencode({
            "SERVICE": "WFS",
            "VERSION": "2.0.0",
            "REQUEST": "GetFeature",
            "TYPENAMES": type_name,
            "OUTPUTFORMAT": "application/json",
            "SRSNAME": "EPSG:{}".format(EPSG),
            "BBOX": "{},{},{},{},EPSG:{}".format(*frame, EPSG),
            "COUNT": PAGE,
            "STARTINDEX": start,
        })
        request = urllib.request.Request(
            "{}?{}".format(WFS, params), headers={"User-Agent": _USER_AGENT}
        )
        # A fixed https address (IGN's Géoplateforme).
        with urllib.request.urlopen(  # nosec B310
            request, timeout=120
        ) as response:
            data = json.load(response)
        page = data.get("features") or []
        features.extend(page)
        if len(page) < PAGE:
            return features
        start += len(page)


def _save(path, key, features, folder):
    from osgeo import gdal

    source = os.path.join(folder, "_{}.geojson".format(key))
    with open(source, "w", encoding="utf-8") as handle:
        json.dump({"type": "FeatureCollection", "features": features}, handle)
    gdal.VectorTranslate(
        path, source, format="GPKG", layerName=key,
        accessMode="update" if os.path.exists(path) else None,
        srcSRS="EPSG:{}".format(EPSG), dstSRS="EPSG:{}".format(EPSG),
    )
    os.remove(source)


def _hatched(color, angle):
    from .dlr_tree_species import _hatched_symbol

    return _hatched_symbol(drawn(color), angle, OUTLINE_MM, HATCH_MM)


def _outline_only(color):
    from qgis.core import QgsFillSymbol

    return QgsFillSymbol.createSimple({
        "style": "no", "outline_color": color,
        "outline_width": str(OUTLINE_MM),
    })


def _style(path, key, qml_path, renderer):
    from qgis.core import QgsVectorLayer

    layer = QgsVectorLayer("{}|layername={}".format(path, key), key, "ogr")
    layer.setRenderer(renderer)
    layer.saveNamedStyle(qml_path)
    layer = None


def _forest_types_style(path, qml_path, present):
    from qgis.core import QgsCategorizedSymbolRenderer, QgsRendererCategory

    categories = [
        QgsRendererCategory(
            name, _hatched(color, _angle(name)),
            "{} / {}".format(name, FOREST_TYPES_JA[name])
            if name in FOREST_TYPES_JA else name,
        )
        for name, color in FOREST_TYPES
        if name in present
    ]
    _style(path, "bd_foret", qml_path,
           QgsCategorizedSymbolRenderer("tfv", categories))


def _single_style(path, key, qml_path, symbol):
    from qgis.core import QgsSingleSymbolRenderer

    _style(path, key, qml_path, QgsSingleSymbolRenderer(symbol))


def _row(color, name, description, hatch=True, angle=CONIFER_ANGLE):
    published, color = color, drawn(color)
    style = (
        "outline {c}, hatch {c} {a:g}°, no fill".format(c=color, a=angle)
        if hatch else "outline {}, no fill".format(color)
    )
    if color != published:
        style += " (published {}, {:.0%} darker)".format(published, DARKEN)
    return {
        "swatch": {
            "outline": color, "hatch": color if hatch else None,
            "angle": angle, "outline_mm": OUTLINE_MM, "hatch_mm": HATCH_MM,
        },
        "name": name,
        "description": description,
        "style": style,
    }


def _legend(path, title, rows, credit, source):
    from .. import legend_pdf

    legend_pdf.write(
        path,
        title,
        "QLAE の既定のスタイル（色は配布元の凡例の色）。書き出した後に"
        "スタイルを変えた場合は、この色と見比べてください。 / The default "
        "style QLAE applies (colours from the publisher's legend); if the "
        "style was changed after export, compare with these colours.",
        rows,
        [credit[1], credit[0], "Service: {} ({})".format(WFS, source)],
    )


def write(folder, folder_member, gt, width, height, wkt, check=None):
    """Fetch the three over the frame into one GeoPackage, with their
    default styles and legends; the layers for the manifest and a
    record."""
    from osgeo import gdal

    gdal.UseExceptions()
    frame = _frame(gt, width, height, wkt)
    path = os.path.join(folder, "france_forest.gpkg")
    if os.path.exists(path):
        os.remove(path)
    member = folder_member + "/france_forest.gpkg"
    layers, counts = [], {}

    def layer(key, name, credit, legend, **extra):
        item = {
            "name": name, "member": member, "kind": "vector",
            "role": "reference", "layer": key,
            "style": "{}/{}.qml".format(folder_member, key),
            "visible": False, "credit": credit,
            "legend": "{}/{}".format(folder_member, legend),
        }
        item.update(extra)
        layers.append(item)

    # BD Forêt v2.
    types = _query(BD_FORET, frame, check)
    for feature in types:
        properties = feature.get("properties") or {}
        properties["tfv"] = _normal(properties.get("tfv"))
    counts["bd_foret"] = len(types)
    if types:
        _save(path, "bd_foret", types, folder)
        present = {f["properties"]["tfv"] for f in types}
        _forest_types_style(path, os.path.join(folder, "bd_foret.qml"),
                            present)
        _legend(
            os.path.join(folder, "bd_foret_legend.pdf"),
            "BD Forêt v2 凡例 / legend",
            [_row(color, name, "", angle=_angle(name))
             for name, color in FOREST_TYPES if name in present],
            CREDIT_BD_FORET, BD_FORET,
        )
        layer("bd_foret", ("Forest types (BD Forêt v2)",
                           "森林の型（BD Forêt v2）"),
              CREDIT_BD_FORET, "bd_foret_legend.pdf")

    # ONF: public forests (state, other), compartments; one at a time.
    forests = _query(ONF_FORESTS, frame, check)
    parcels = _query(ONF_PARCELS, frame, check)
    onf_rows = []
    for key, state, name, label in (
        ("onf_state", "OUI", ("State forests (ONF)", "国有林（ONF）"),
         "Forêt domaniale"),
        ("onf_other", "NON", ("Other public forests (ONF)",
                              "市町村有林など（ONF）"),
         "Forêt non domaniale"),
    ):
        part = [f for f in forests
                if (f.get("properties") or {}).get("cdom_frt") == state]
        counts[key] = len(part)
        if not part:
            continue
        _save(path, key, part, folder)
        color = ONF_COLORS[state]
        _single_style(path, key, os.path.join(folder, key + ".qml"),
                      _hatched(color, BROADLEAF_ANGLE))
        onf_rows.append(_row(color, "{} / {}".format(name[1], name[0]),
                             label, angle=BROADLEAF_ANGLE))
        layer(key, name, CREDIT_ONF, "onf_legend.pdf",
              excludes="onf_public")
    counts["onf_parcels"] = len(parcels)
    if parcels:
        _save(path, "onf_parcels", parcels, folder)
        _single_style(path, "onf_parcels",
                      os.path.join(folder, "onf_parcels.qml"),
                      _outline_only(PARCEL_COLOR))
        onf_rows.append(_row(PARCEL_COLOR, "林班（ONF） / Forest "
                             "compartments (ONF)", "Parcelle forestière",
                             hatch=False))
        layer("onf_parcels", ("Forest compartments (ONF)", "林班（ONF）"),
              CREDIT_ONF, "onf_legend.pdf", excludes="onf_public")
    if onf_rows:
        _legend(os.path.join(folder, "onf_legend.pdf"),
                "ONF 公有林 凡例 / ONF public forests legend", onf_rows,
                CREDIT_ONF, ONF_FORESTS + ", " + ONF_PARCELS)
    return layers, {"service": WFS, "features": counts}
