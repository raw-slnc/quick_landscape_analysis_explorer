# -*- coding: utf-8 -*-
"""Japan: GSI elevation tiles, VIRTUAL SHIZUOKA, Nagano Prefecture."""

CODE = "JP"
NAME = ("Japan", "日本")

JAPAN_BBOX = (122.0, 20.0, 154.0, 46.0)
SHIZUOKA_BBOX = (137.47410694, 34.57213583, 139.17655861, 35.64595651)
NAGANO_BBOX = (137.30, 35.15, 138.90, 37.05)
GIFU_BBOX = (136.27, 35.13, 137.66, 36.47)

_SLOW = (
    "Fetching a large area takes time.",
    "広い範囲の取得は時間がかかります。",
)
_GSI_FACTS = {
    "provider": "Geospatial Information Authority of Japan",
    "attribution": "国土地理院標高タイル",
    "service": "https://maps.gsi.go.jp/development/ichiran.html",
}
_NAGANO = ("Nagano", "長野県")
# The mesh shows published GeoTIFF tiles, not a promise that every pixel in
# one has an elevation value.
_SABO_TILES = {
    "epsg": 6676,
    "cell_w": 3000.0,
    "cell_h": 2500.0,
    "origin": (-108000.0, 115000.0),
}
_RINMU_TILES = {
    "epsg": 6676,
    "cell_w": 1000.0,
    "cell_h": 750.0,
    "origin": (0.0, 0.0),
}
_GIFU_SHEETS = {
    "epsg": 2449,
    "cell_w": 2000.0,
    "cell_h": 1500.0,
    "origin": (0.0, 0.0),
}

OPTION = {
    "key": "japan_regional",
    "label": ("CS Valley, valley flow", "CS Valley・沢の成立"),
    "tooltip": (
        "Adds the CS Valley (prototype) at two gates (High, Low): "
        "the CS Map with only what it colours as valleys kept (streams, "
        "springs, hollows), the rest faint; and the valley flow "
        "(prototype): how much water gathers along the valleys (MFD), in "
        "light blue, to see which hollows have become streams. "
        "Made from the DEM. With GSI DEM1A 1 m, also the Forestry Agency's "
        "national forest resource mesh (20 m, species coloured in KAWAI "
        "STYLE, lines where a cell has more than one); with VIRTUAL "
        "SHIZUOKA, also its orthophoto, drawn under the other layers. They "
        "are off at "
        "first. With VIRTUAL SHIZUOKA, GSI DEM1A 1 m, the Nagano 0.5 m DEMs "
        "and Gifu elevation grids only.",
        "CS Valley（試作）をゲート高・低の2種類で足します：CS立体図のうち"
        "沢・湧水・窪地など凹んで見える所だけを残し、ほかは薄くしたものです。"
        "あわせて沢の成立（試作）：谷に集まる水の量（MFD）を水色で示し、"
        "凹みが沢として成り立っているかを見ます。DEMから作ります。"
        "国土地理院 DEM1A 1 m のときは、林野庁の全国森林資源メッシュ"
        "（20 m、樹種をKAWAI STYLEで塗り分け、1マスに複数の樹種があれば線）も、"
        "VIRTUAL SHIZUOKA のときは、オルソ画像（ほかのレイヤーの下に描く）も足します。"
        "最初はオフです。"
        "VIRTUAL SHIZUOKA、国土地理院 DEM1A 1 m、長野県の 0.5 m DEM、"
        "岐阜県のグリッド標高データの"
        "ときだけ使えます。",
    ),
    "route": "japan_regional",
    # The DEM sources it is made for (the fine ones: VIRTUAL SHIZUOKA, GSI
    # 1 m, Nagano 0.5 m, Gifu grids); with another source the check is greyed.
    "sources": ("vs_lp", "gsi:1m", "nagano_sabo", "nagano_rinmu", "gifu_grid"),
}

GROUPS = [
    {
        "label": (
            "GSI elevation tiles (Japan)",
            "国土地理院 標高タイル（日本）",
        ),
        "region": JAPAN_BBOX,
        "sources": [
            {
                "key": "gsi:best",
                "label": (
                    "GSI best available",
                    "国土地理院 利用可能な最高解像度",
                ),
                # dem_loader: the first of DEM1A, DEM5A, DEM10B with any
                # height in the area is used for all of it, not mixed.
                "note": (
                    (
                        "Tries 1 m, then 5 m, then 10 m.",
                        "1 m→5 m→10 mの順に探します。",
                    ),
                    (
                        "One resolution for the whole area.",
                        "範囲全体を1つの解像度で取ります。",
                    ),
                    (
                        "Partial 1 m leaves the rest empty.",
                        "1 mが一部だけなら残りは空白です。",
                    ),
                ),
                "facts": _GSI_FACTS,
            },
            {
                "key": "gsi:1m",
                "label": (
                    "GSI DEM1A 1 m (laser survey areas)",
                    "国土地理院 DEM1A 1 m（航空レーザ測量範囲）",
                ),
                "note": (
                    ("1 m tiles", "1 mタイル"),
                    (
                        "Laser survey areas only.",
                        "航空レーザ測量の範囲だけです。",
                    ),
                ),
                "facts": _GSI_FACTS,
            },
            {
                "key": "gsi:5m",
                "label": ("GSI DEM5A 5 m", "国土地理院 DEM5A 5 m"),
                "facts": _GSI_FACTS,
            },
            {
                "key": "gsi:10m",
                "label": ("GSI DEM10B 10 m", "国土地理院 DEM10B 10 m"),
                "facts": _GSI_FACTS,
            },
        ],
    },
    {
        "label": ("VIRTUAL SHIZUOKA (Shizuoka)", "VIRTUAL SHIZUOKA（静岡県）"),
        "region": SHIZUOKA_BBOX,
        "sources": [
            {
                "key": "vs_lp",
                "label": ("VS LP/Grid 0.5 m DTM", "VS LP/Grid 0.5 m DTM"),
                "place": ("Shizuoka", "静岡県"),
                # VS's grid leaves parts of the coast out (the point cloud of
                # the same year has them).
                "note": (
                    ("0.5 m tiles", "0.5 mタイル"),
                    _SLOW,
                    (
                        "Parts of the coast may be missing.",
                        "海岸部には欠けがある場合があります。",
                    ),
                ),
                "facts": {
                    "provider": "Shizuoka Prefecture (VIRTUAL SHIZUOKA)",
                    "dataset": "VS LP/Grid 0.5m DTM",
                    "licence": "CC BY 4.0",
                },
                # Whole-prefecture guide; individual coastal cells may lack
                # values even though the source covers the prefecture.
                "coverage": {"whole_region": True},
                "outline": ("file",),
            },
        ],
    },
    {
        "label": ("Nagano Prefecture open data", "長野県オープンデータ"),
        "region": NAGANO_BBOX,
        "sources": [
            {
                "key": "nagano_sabo",
                "label": (
                    "Nagano Sabo R3-4 0.5 m DEM (2021-2025)",
                    "長野県 砂防課 R3-4 0.5 m DEM（2021〜2025）",
                ),
                "place": _NAGANO,
                "note": (
                    ("0.5 m tiles", "0.5 mタイル"),
                    _SLOW,
                    (
                        "Mesh: published tiles; may have gaps.",
                        "網目は公開タイル。欠測もあります。",
                    ),
                ),
                "facts": {
                    "provider": "Nagano Prefecture (Sabo Division)",
                    "dataset": "Nagano Sabo R3-4 0.5m DEM",
                    "service": ('https://www.geospatial.jp/ckan/dataset/r3'
                                '-4-50cmdem'),
                },
                "coverage": _SABO_TILES,
                "outline": ("file",),
            },
            {
                "key": "nagano_rinmu",
                "label": (
                    "Nagano Rinmu 0.5 m DEM (2013-2014)",
                    "長野県 林務部 0.5 m DEM（2013〜2014）",
                ),
                "place": _NAGANO,
                "note": (
                    ("0.5 m tiles", "0.5 mタイル"),
                    _SLOW,
                    (
                        "Mesh: published tiles; may have gaps.",
                        "網目は公開タイル。欠測もあります。",
                    ),
                ),
                "facts": {
                    "provider": "Nagano Prefecture (Forestry Department)",
                    "dataset": "Nagano Rinmu 0.5m DEM",
                    "service": ('https://www.geospatial.jp/ckan/dataset/na'
                                'gano-dem'),
                },
                "coverage": _RINMU_TILES,
                "outline": ("file",),
            },
        ],
    },
    {
        "label": ("Gifu Prefecture elevation data", "岐阜県 標高データ"),
        "region": GIFU_BBOX,
        "sources": [
            {
                "key": "gifu_grid",
                "label": (
                    "Gifu published elevation grids",
                    "岐阜県 公開グリッド標高データ",
                ),
                "place": ("Gifu", "岐阜県"),
                "note": (
                    (
                        "Mesh: linked ZIPs; grids vary by sheet.",
                        "網目はZIPの範囲。格子は図郭で違います。",
                    ),
                    _SLOW,
                    (
                        "Non-commercial, credit; survey law.",
                        "非営利・出典表示と測量法の条件あり。",
                    ),
                ),
                "facts": {
                    "provider": "Gifu Prefecture",
                    "dataset": "Gifu elevation grid data",
                    "service": "https://gis-gifu.jp/gifu/Map?mid=7",
                    "terms": (
                        "https://gis-gifu.jp/gifu/Agreement?IsPost=False"
                        "&MapId=7&RequestPage=%2Fgifu%2FMap%3Fmid%3D7"
                    ),
                    "attribution": "岐阜県 標高データマップ",
                },
                "coverage": _GIFU_SHEETS,
                "outline": ("file",),
            },
        ],
    },
]
