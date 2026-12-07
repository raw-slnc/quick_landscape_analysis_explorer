# -*- coding: utf-8 -*-
"""France: IGN LiDAR HD."""

CODE = "FR"
NAME = ("France", "フランス")

FRANCE_BBOX = (-5.5, 41.2, 9.8, 51.2)

OPTION = {
    "key": "france_regional",
    "label": ("CS Valley, valley flow", "CS Valley・沢の成立"),
    "tooltip": (
        "Adds the CS Valley (prototype) at two gates (High, Low): "
        "the CS Map with only what it colours as valleys kept (streams, "
        "springs, hollows), the rest faint; and the valley flow "
        "(prototype): how much water gathers along the valleys (MFD), in "
        "light blue, to see which hollows have become streams. "
        "Made from the DEM. Also the forest types (BD Forêt v2) and the "
        "ONF public forests and forest compartments, and IGN's orthophoto "
        "(BD ORTHO), drawn under the other layers. They are off at first. "
        "With IGN "
        "LiDAR HD only.",
        "CS Valley（試作）をゲート高・低の2種類で足します：CS立体図のうち"
        "沢・湧水・窪地など凹んで見える所だけを残し、ほかは薄くしたものです。"
        "あわせて沢の成立（試作）：谷に集まる水の量（MFD）を水色で示し、"
        "凹みが沢として成り立っているかを見ます。DEMから作ります。"
        "あわせて森林の型（BD Forêt v2）と、ONF の公有林・林班、"
        "IGN のオルソフォト（BD ORTHO、ほかのレイヤーの下に描く）も足します。"
        "最初はオフです。IGN LiDAR HD のときだけ使えます。",
    ),
    "route": "france_regional",
    # The DEM sources it is made for; with another source the check is
    # greyed.
    "sources": ("ign_mnt",),
}

GROUPS = [
    {
        "label": ("France open data", "フランス オープンデータ"),
        "region": FRANCE_BBOX,
        "sources": [
            {
                "key": "ign_mnt",
                "label": ("IGN LiDAR HD MNT 0.5 m", "IGN LiDAR HD MNT 0.5 m"),
                "note": (
                    ("0.5 m", "0.5 m"),
                    (
                        "Not all of France is covered yet.",
                        "フランス全土はまだ覆われていません。",
                    ),
                ),
                "facts": {
                    "provider": ("IGN (Institut national de l'information "
                                 'géographique et forestière)'),
                    "dataset": "IGN LiDAR HD MNT 0.5m",
                    "licence": "Licence Ouverte / Open Licence (Etalab 2.0)",
                    "service": "https://data.geopf.fr/wms-r/wms",
                },
                # 1 km tiles in Lambert-93, from IGN's list of LiDAR HD
                # tiles; new tiles are published every few weeks.
                "coverage": {
                    "epsg": 2154,
                    "cell_w": 1000.0,
                    "cell_h": 1000.0,
                    "origin": (0.0, 8000000.0),
                    "check_days": 7,
                    "ask_first": True,
                },
                "outline": ("country", "FR", (-5.5, 41.0, 10.0, 51.5)),
                "ask_update": (
                    '<p>IGN has published about {count:,} new tiles of '
                    'LiDAR HD since the '
                    "coverage mesh on the preview was made.</p>"
                    '<p>The mesh only shows where data can be fetched; '
                    'fetching itself '
                    'works without updating it. Updating reads the list '
                    'of the new tiles '
                    "(about {seconds} s, in the background).</p>"
                    '<p><a href="qlae:coverage-update">Update the mesh</a>'
                    '&nbsp;&nbsp;&nbsp;<a href="qlae:coverage-later">Not '
                    'now</a> '
                    "(asked again in a week)</p>",
                    "<p>プレビューの網目を作ったあとに、IGN が LiDAR HD のタイルを"
                    "約{count:,}枚公開しています。</p>"
                    "<p>網目は取得できる範囲の目安で、更新しなくても取得はできます。"
                    "更新すると、新しいタイルの一覧を読みます（約{seconds}秒、裏で行います）。</p>"
                    '<p><a href="qlae:coverage-update">網目を更新する</a>'
                    '&nbsp;&nbsp;&nbsp;<a href="qlae:coverage-later">今はしない</a>'
                    "（1週間後にまた確認します）</p>",
                ),
                "updated": (
                    "The France coverage mesh is up to date.",
                    "フランスの範囲の網目を更新しました。",
                ),
            },
        ],
    },
]
