# Japan

What Quick Landscape Analysis Explorer does particularly for Japan. The
settings are in `terrain/sources/japan.py`; the regional analysis is done
by `terrain/sources/japan_regional.py`, which calls the modules below.

## Regional analysis

One check, "CS Valley, valley flow", under the analysis checks, for these
DEM sources only: VIRTUAL SHIZUOKA, GSI DEM1A 1 m, the Nagano 0.5 m DEMs
(Sabo, Rinmu) and Gifu elevation grids; with another source it is greyed.
It runs with the basic analysis and is kept in the same analysis ZIP
(`regional/japan_regional/`). Its layers are off at first, in the layer
panel and in analysis management.

What it adds depends on the DEM source:

| DEM source | CS Valley, valley flow | Forest resource mesh | VS orthophoto |
| --- | --- | --- | --- |
| GSI DEM1A 1 m | yes | yes | |
| VIRTUAL SHIZUOKA (VS LP/Grid 0.5 m DTM) | yes | | yes |
| Nagano 0.5 m DEMs, Gifu grids | yes | | |

If the mesh or the orthophoto cannot be fetched, the rest is kept and the
finish message says which could not be made.

### CS Valley and valley flow (prototypes)

`terrain/sources/cs_valley.py`, shared with the regional analyses of
Germany and France. Made from the analysis DEM; no new data.

- **CS Valley** (Gate High, Gate Low): the CS Map with only what it colours
  as valleys kept (streams, springs, hollows), the rest faint. One gate is
  ticked at a time.
- **Valley flow (MFD)**: how much water gathers along the valleys, in light
  blue, to see which hollows have become streams. Computed on the analysis
  frame only: the area above the frame is not counted.

## Published data: national forest resource mesh (GSI DEM1A 1 m)

`terrain/sources/japan_forest_mesh.py`. The Forestry Agency's 全国森林資源
メッシュ, listed under Regional, Published data, in analysis management.

- Read from the mesh's vector tiles (`fr_mesh20m_pbf_2025`, published at
  zoom 13 to 16) over the analysis frame, at zoom 15: the same cells and
  values as zoom 16, with fewer requests. A tile without forest is not
  published and is skipped.
- The forests are the national forests and the private forests of the
  regional forest plans, in 20 m cells of the plane rectangular system of
  the place. A cell crossing a tile's edge comes in pieces; they are joined
  back by their id (`mvt_id`) where pieces of one id lie side by side (the
  ids repeat between the sheets the mesh was made from). The cells whose
  centre is in the frame are kept, in the frame's CRS
  (`forest_mesh.gpkg`, layer `forest_mesh`).
- Their values as published: 林種, 森林簿樹種1–3, 林齢, 森林簿年月日, 樹冠高,
  レーザ解析樹種, 立木密度, 平均標高, 計測年月日 (a column the tiles have no
  data for is left empty). Two are added:
  - 塗りの樹種 (the species the cell is coloured by): 森林簿樹種1. The
    register lists the species in the order of their shares, without the
    shares, so the first is the largest. Where there is no register, the
    laser's species.
  - 樹種の数 (species in the cell): over 森林簿樹種1–3 and レーザ解析樹種.
    The laser's その他N and その他L are counted as その他針葉樹 and 広葉樹.

### Style: KAWAI STYLE

The author's colouring of species, the colours the author has long used in
practice, named in honour of Mr. Kawai; not an official scheme. The mesh
has about fifteen species names for the whole country, each put in a group:

| Group | Species | Colour |
| --- | --- | --- |
| ① Main | スギ (sugi) | `#ff9e17` |
| | ヒノキ類 (hinoki) | `#fafaaf` |
| ② Other main conifers | マツ類 (pines), その他針葉樹 (other conifers) | `#ff2323` |
| | カラマツ (larch), エゾマツ (Ezo spruce) | `#e93a34` |
| | トドマツ (Todo fir) | `#d2536a` |
| ③ | ヒバ (hiba) | `#cb5cb7` |
| ④ | 広葉樹 (broadleaves) | `#31e1c1` |
| ⑤ | タケ (bamboo) | `#1ce611` |
| ⑥ | クヌギ (kunugi) | `#2323ff` |
| ⑦ Other land | 伐採跡地, 新植地, 針広混交林, その他 | `#aaaaaa` |

A species name other than these (if an update of the data renames or adds
one) is drawn white with a grey outline: "Species not listed above".

Over the fill, thin black lines (0.1 mm, 1.5 mm apart) where a cell has
more than one species: 2 hatched, 3 cross-hatched, 4 dotted. They are
aligned to the map, so they run on across the cells. The lines carry no
colour of their own: coloured lines would make the map hard to read.

The layer is drawn multiplied at 40% opacity, so the relief maps under it
show through. It is an ordinary QGIS style (`forest_mesh.qml`) and can be
changed. When a GeoPDF with the mesh is exported, its legend PDF
(`forest_mesh_legend.pdf`) is written in the same folder. The legend PDF is
also kept in the analysis ZIP (`regional/japan_regional/`).

### Source and notes

- Source: Forestry Agency of Japan, national forest resource mesh
  (https://www.geospatial.jp/ckan/organization/rinya), Public Data License
  1.0. Processed by Quick Landscape Analysis Explorer: cells rebuilt from
  the vector tiles, cut to the area, the number of species added.
- The values come from forest registers and laser surveys as of each one's
  date (森林簿年月日, 計測年月日). They are not the present state, they have
  errors, they do not match the land registry, and they prove no ownership,
  boundary or area.

## Data: VIRTUAL SHIZUOKA orthophoto (VS LP/Grid 0.5 m DTM)

`terrain/sources/vs_orthophoto.py`. Listed under Regional, Data
("Orthophoto VIRTUAL SHIZUOKA") and ticked like the other
layers. The preview draws it under the other ticked layers, right above the
base map; in the layer panel it stays in the analysis's Data group.

- VS publishes it as tiles (LP/Ortho in its S3 bucket), one ZIP each: a
  GeoTIFF with a world file and no CRS (EPSG:6676, plane rectangular VIII).
  The tiles are 400 × 300 m at 20 cm (about 4 to 7 MB); in 2022 they are
  1000 × 750 m at 25 cm (about 20 to 30 MB), and the same names mean other
  places (a Z curve, as Forestry Operations Lite handles them).
- The newest survey is used. Going from the newest year back (2025, 2022,
  2021, 2020, 2019), a tile is taken only for the part of the preview the
  newer tiles leave.
- The tiles over the preview (the GeoPDF's area) are fetched before the
  analysis and kept with the DEM's tiles (`vs_ortho/<year>/<code>.zip`,
  in the QGIS run or the QLAE folder), and used again for the same place.
- Laid older first, newer on top, cut to the preview, at most 5,000 pixels
  on the longer side and never finer than the photo (0.2 m; 0.25 m where
  the 2022 survey is used). Kept as a JPEG-compressed GeoTIFF
  (`orthophoto.tif`); the sea outside the tiles is left transparent.
- There is no limit on the tiles. A wide preview takes long the first
  time and takes much space: A3 at 1:20,000 needs some 420 tiles of
  400 × 300 m, about 2 GB. While they are fetched, the Status section shows
  the tiles done and the data received.
- Source: Shizuoka Prefecture, VIRTUAL SHIZUOKA (the years used),
  CC BY 4.0. Cut to the area, resampled.
