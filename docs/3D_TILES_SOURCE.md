# 3D Tiles source (3DT-1)

Remote OGC 3D Tiles is a third way to get buildings into the scene, next to files and 3DCityDB. It loads **context buildings**: complete buildings around a building, the 3D cursor or a lon/lat point, as plain Blender meshes placed exactly on the scene origin. One of them becomes a CityGML building only when the user adopts it with **Make City Object**.

## Code

| Part | File | bpy |
|---|---|---|
| Tileset traversal, b3dm / glb / cmpt decoding, unsupported reporting | `shared/tiles3d/fmt.py` | no (numpy) |
| HTTP / file fetch, cache, authentication scoping | `shared/tiles3d/net.py` | no |
| Source configuration, AOI, ECEF → scene CRS, geometry-check adapter | `shared/tiles3d/geo.py` | no (pyproj) |
| One load (worker thread) | `shared/tiles3d/pipeline.py` | no |
| Properties, operators, mesh builder, adoption helper | `ops/tiles3d.py` | yes |
| Open tab → **3D Tiles (URL)** sub-panel | `ui/tiles3d_panel.py` | yes |

Changes to existing files:
- `__init__.py`: registration, plus one box in the Open panel.
- `shared/georef.py`: 3D Tiles objects keep the World georeference in use and bind the scene CRS.
- `shared/export_scope.py`: `identity_conflicts`, checked before every export.
- `ui/workflow_panels.py`: Make City Object identity policy.
- `blender_manifest.toml`: network permission text.

Reused unchanged: `common/background_job` (worker + main-thread steps), `shared/georef` / `import_origin.center_origin` (CRS, origin), `citydb/credentials` (session + OS keychain), `shared/geometry_checks.check_building` (geometry check), `modeltyper` (Make City Object), `shared/export_scope.is_plain_blender_object` (plain meshes are not exported).

## Flow

1. **Area.** The AOI is one of:
   - **Selection:** the bbox of the selected objects plus the World origin.
   - **3D Cursor.**
   - **Lon / Lat:** WGS 84. This works in an empty scene. **Find** next to the place field asks OpenStreetMap Nominatim (`shared/geocode.py`, free, no key; one request per second, identifying User-Agent, only on a button press) and sets Lon / Lat. Choosing a catalogue source also sets its point.

   Selection and 3D Cursor need a georeferenced scene (open city data or Set Origin first). An empty scene loaded around Lon / Lat gets the source's national grid (RD New, LV95, ...) or else the UTM zone of the point (`geo.scene_crs_for`: ETRS89 / UTM 258zz in Europe, WGS 84 / UTM elsewhere), so a German preset used at Berlin gets zone 33.

   Then the **buffer** is added (default 100 m, at most 2 km).
2. **Worker** (`pipeline.run`, no bpy):
   - Fetch the root tileset, always fresh. A changed `asset.version` / `tilesetVersion` clears that tileset's cache.
   - Select the contents whose bounding volume meets the AOI. External tilesets are followed and `transform`s are chained. REPLACE keeps the deepest content, ADD keeps every level. The chained tile `transform` is applied to the decoded positions (it was only used for the selection until 2026-12-22; basemap.de places every tile with one).
   - Stop before downloading when the selection exceeds **Max tiles** (default 40).
   - Download (cached), decode, transform every vertex in float64, and keep each building whose bbox meets the AOI. Buildings are kept whole, never clipped.
   - Optionally run the geometry check.
3. **Main thread** (`LoadRun`, 8 buildings per timer step; all at once under `-b`):
   - In an empty scene, set the World CRS and origin (source scene CRS; T01 rule: centre rounded to 100 m, Z = min).
   - Build one mesh object per building in the collection `3D Tiles: <source>`.
   - Write the load record to `scene["cgml3_tiles3d_last"]` and to the text block `tiles3d_load`, and report a summary with every unsupported item.

## Sources: CRS and heights are configuration

`geo.SourceConfig` says how a source's ECEF coordinates and heights are to be read. Nothing in the code is specific to one city:

| Field | Meaning | Hamburg LoD3 preset |
|---|---|---|
| `url` | root `tileset.json` | `https://www.daten-hamburg.de/gdi3d/datasource-data/LoD3_untexturiert/tileset.json` (default) |
| `geocentric_crs` / `geographic_crs` | datum of the ECEF coordinates | `EPSG:4936` / `EPSG:4937` (ETRS89) |
| `height_mode` | `AS_DELIVERED` (h already in `vertical_crs`), `ELLIPSOIDAL` (keep h), `ELLIPSOIDAL_TO_VERTICAL` (PROJ geoid grid, refused if missing) | `AS_DELIVERED` |
| `vertical_crs` | vertical datum of Z | `EPSG:7837` (DHHN2016) |
| `default_scene_crs` | CRS for a scene without one | `EPSG:25832` |
| `id_property` | batch-table property with the building id | `id` |
| `attribution` / `licence` | shown in the panel and the report, stored on objects | LGV; licence of the service **not confirmed** |

- The presets live in `shared/tiles3d/catalog.json` (see "Source catalogue" below); `HH_LOD3` is the default. Choosing a preset sets its URL, the Textures default and the Lon/Lat point. `.../LoD3_tex20cm_Area1/tileset.json` answered 404 on 2026-12-22; `LoD3_tex20cm` covers the same area.
- Enum numbers are fixed (`number` in catalog.json, never reused; 2 = Custom), so a new preset never changes the source of a saved .blend.
- **Custom endpoint** exposes every field. Its URL defaults to the Hamburg LoD3 URL and accepts `https://`, `http://` and `file://`.
- A preset's URL can be replaced as well.
- A scene that already has a CRS gets the tiles transformed into it: ECEF is CRS-neutral, so there is no CRS conflict.

Verified for Hamburg (2026-12-22): read with the preset, the tiles match LGV's LoD3 CityGML of the same buildings to 0.1 mm.

### Source catalogue (`catalog.json`)

One entry per root `tileset.json`, grouped by meaning: `place` (country, ISO `country_code`, region, city, `local_name`, a lon/lat point with buildings), `content` (theme, LoD, textured), `georef` (the fields above plus a `note` on how the heights were judged), `provenance` (attribution, licence, `listed_in`, `found_via`, `verified` date). `geo.load_catalog` refuses duplicate keys, numbers or URLs. The dropdown and the search button (magnifier next to it, `cgml3.tiles3d_search_source`) show "Country › City (local name) — name", so typing a country, city, state or LoD finds a source.

Sources were taken from [awesome-citygml](https://github.com/OloOcki/awesome-citygml) (clone in `C:\digitalTwinEditors\awesome-citygml`, commit ec723cb): the list itself has no tileset URLs, so the viewers it links (VC Map, Terria, masterportal, PLATEAU catalogue, ...) were read for their 3D Tiles layers. On 2026-12-22 a source went into the catalogue only when the add-on's own pipeline loaded buildings at its lon/lat point (60 m buffer): Hamburg (3), 11 German states and Berlin textured via virtualcitymap.de, Bremen (3), Helsinki mesh 2017, Rotterdam textured, Poznań (3). Once `EXT_structural_metadata` tables were read: basemap.de (all of Germany, BKG), Schleswig-Holstein, Freiburg (2), Rotterdam LoD2. 28 sources, all loading on 2026-12-22.

Heights: the virtualcitySYSTEMS-produced services (virtualcitymap.de, 3d.bremen.de, 3drotterdam.nl, sip.poznan.pl, 3d.freiburg.de) and basemap.de (pg2b3dm) write national normal heights into the ellipsoidal slot like Hamburg; the lowest building vertex at 19 city centres matched the known ground (DHHN2016, NAP, EVRF2007-PL; basemap.de at Hamburg 3.95 m against the Hamburg LoD2 service's 3.96 m), 40–45 m below the ellipsoid. They are `AS_DELIVERED` with that vertical CRS; their horizontal placement was not compared with CityGML. Helsinki keeps the spec reading (`ELLIPSOIDAL`, not checked).

virtualcitymap.de is a vendor demo, not the state survey offices: its uuid URLs can change.

Answered as 3D Tiles but **not loadable yet** (2026-12-22), with the reason the pipeline gave:

| Source | URL (root) | Reason |
|---|---|---|
| Switzerland swissBUILDINGS3D / swissTLM3D | `https://3d.geo.admin.ch/ch.swisstopo.swissbuildings3d.3d/v1/tileset.json` | `KHR_draco_mesh_compression` |
| Netherlands 3DBAG LoD1.2/1.3/2.2 | `https://data.3dbag.nl/latest/cesium3dtiles/lod22/tileset.json` | `EXT_meshopt_compression`; loads as CityJSON instead (see "CityJSON (URL)") |
| Netherlands PDOK 3D Basisvoorziening | `https://api.pdok.nl/kadaster/3d-basisvoorziening/ogc/v1/collections/gebouwen/3dtiles/tileset.json` | `3DTILES_content_gltf` required, meshopt |
| Japan PLATEAU (22 wards tried, e.g. Tokyo Chiyoda LoD2) | from `https://api.plateau.reearth.io/datacatalog/plateau-datasets` | `KHR_draco_mesh_compression` |
| Germany NRW LoD2 (OGC API) | `https://ogc-api.nrw.de/3dg/v1/collections/building/3dtiles?f=json` | implicit tiling |
| Helsinki LoD1/LoD2 | `https://kartta.hel.fi/3d/datasource-data/16fc3fd5-df6d-4f48-bfd5-9aeee430a02f/tileset.json` | Draco + KTX2 (`KHR_texture_basisu`) |
| Lyon / Villeurbanne 2018 (LIRIS) | `https://dataset-dl.liris.cnrs.fr/three-d-tiles-lyon-metropolis/2018/Lyon_2018/tileset.json` | coordinates in EPSG:3946, not ECEF |
| Linz 2026, Freiburg surroundings, Helsinki bridges, Poznań bridges / Ostrów Tumski | — | no building at the point tried |
| Bremen / Freiburg / Rotterdam meshes | — | no feature ids, or more than 40 tiles at the point |

## CityJSON (URL)

A second web source in the Open tab, below 3D Tiles: an OGC API Features `/items` URL that answers a `bbox` query with CityJSON (`FeatureCollection` whose `metadata` is the CityJSON header and whose `features` are `CityJSONFeature`s). The first and only preset is 3DBAG (`shared/cityjson_sources.json`, same place/content/provenance groups as `catalog.json`; `https://api.3dbag.nl/collections/pand/items`, bbox in EPSG:28992, data in EPSG:7415 = RD New + NAP, CC BY 4.0).

- Area: the 3D Tiles panel's (Selection / 3D Cursor / Lon-Lat, buffer); choosing the source sets the Lon/Lat point (default Amsterdam, Dam Square); with no area given (nothing selected) or a point outside the Netherlands, Load uses that point and says so. The scene-CRS rectangle is transformed into the service's bbox CRS when they differ.
- A scene bound to another CRS (e.g. Hamburg in EPSG:25832) is refused before anything is downloaded, with the CRS message of every import; open a new file for the Netherlands.
- Windowed check 2026-12-22 (isolated profile, modal job as in the UI): empty scene, Delft, 30 m: 25 buildings in 3.3 s.
- Background job (`ops/cityjson_url.py`, `shared/cityjson_api.py`): follows `next` links, keeps a feature once across pages, brings every page's vertices onto the first page's `transform`, refuses more than *Max buildings* (300) instead of loading part of the area, merges with `cityjson_index.build_subdocument` and writes `<cache>/cityjson_url/<source>_<bbox>.city.json`.
- That file is opened like any CityJSON file (`import_cityjson_with_builder`, chosen LoD, default 2.2): the buildings are city objects with surface classes and the 3DBAG attributes, not plain meshes, and they export like opened CityJSON.
- `georef.same_crs` now resolves a compound EPSG code to its horizontal part (EPSG:7415 = EPSG:28992), so 3DBAG loads into a scene in RD New and the reverse.
- Measured 2026-12-22 (`scripts/headless/eval_cityjson_url_3dbag.py`, network): Delft, 50 m: 56 buildings with Ground/Roof/Wall surfaces in 13 s; 100 m: 186 buildings in 4 pages, 24 s (the service answers ~50 per page).
- Tests: `scripts/tests/unit/test_cityjson_api.py` (two pages, other transform, repeated feature, cap), `scripts/headless/test_cityjson_url_load.py` (local service: bbox, city objects, CRS, placement, semantics).

## Objects

One plain mesh per source building:
- The source triangles are kept as they are.
- **Weld vertices** (1 mm) and **Merge coplanar triangles** (0.1°) are optional and off by default.

| Property | Content |
|---|---|
| `tiles3d_source_id` | source building id (batch-table `id`; for content without ids `<tile>#<n>`) |
| `tiles3d_persistent_id` | False when the id was made up from tile + feature index |
| `tiles3d_uuid` | internal UUID, independent of any gml:id |
| `tiles3d_source`, `tiles3d_source_name`, `tiles3d_url`, `tiles3d_content` | where it came from (URLs without query strings) |
| `tiles3d_crs`, `tiles3d_placement`, `tiles3d_height_mode` | how it was placed |
| `tiles3d_attributes_json`, `tiles3d:<key>` | source attributes (keys whose UTF-8 was read as Latin-1 are repaired) |
| `tiles3d_geometry_check` | `{codes, closed}` of the geometry check |
| `tiles3d_attribution`, `cgml3_source_kind = "3dtiles"` | |

Not set before adoption: `gml_id`, `cgml3_feature`. The object is therefore plain, and the CityGML / CityJSON writers skip it (B79). The export summary names it.

**No duplicates:** a load skips every source id already present in the scene, whether it is a 3D Tiles object or a city object whose `gml_id` equals the id. The report counts them.

## Textures

**Textures** (off by default; Hamburg is untextured) also reads the base-colour texture:
- **Texture coordinates:** `TEXCOORD_n`, with `KHR_texture_transform` applied and V flipped for Blender.
- **Images:** embedded, `data:` URIs, or relative to the content (fetched like content); PNG, JPEG and WebP (`EXT_texture_webp`).
- **Result:** one material per image, with the image packed into the .blend.

Without textures, buildings get one shared material per base colour.

Not in this phase:
- KTX2 / Basis (reported; geometry loads without the texture).
- Atlas generation, baking and UV remapping.

**Make City Object** replaces the face materials with semantic ones, so an adopted textured building loses its texture for now. A later appearance step can map the kept UVs to CityGML ParameterizedTexture, because the UVs and images stay on the mesh until adoption.

## Unsupported structures are reported, not skipped silently

Every case below gets a stable code, is counted in the report (`_NOTE_TEXT` in `ops/tiles3d.py`), and the rest of the load goes on:

| Category | Codes |
|---|---|
| Tileset structure | `IMPLICIT_TILING`, `TILESET_EXTENSION_REQUIRED`, `TILESET_VERSION`, `BOUNDING_VOLUME` |
| Content type | `CONTENT_I3DM`, `CONTENT_PNTS`, `CONTENT_VCTR`, `CONTENT_GEOM`, `CONTENT_GLTF_JSON`, `CONTENT_UNKNOWN` |
| glTF | `GLTF_EXTENSION_REQUIRED` (Draco, meshopt, …), `GLTF_PRIMITIVE_MODE`, `GLTF_SPARSE_ACCESSOR`, `GLTF_NORMALIZED_ATTRIBUTE`, `GLTF_EXTERNAL_BUFFER`, `B3DM_LEGACY_HEADER` |
| Feature ids and metadata | `BATCH_TABLE_BINARY_PROPERTY`, `BATCH_TABLE_HIERARCHY`, `NO_FEATURE_IDS`, `FEATURE_METADATA_NOT_READ` |
| Textures | `TEXTURE_KTX2`, `TEXTURE_FORMAT` |
| Fetching | `AUTH_REQUIRED`, `AUTH_REJECTED`, `HTTP_ERROR`, `FETCH_FAILED` |

Two codes end the load before any download:
- `TOO_MANY_TILES`: the AOI needs more content tiles than **Max tiles** allows.
- A root tileset that cannot be read.

`box` and `sphere` volumes are tested conservatively: the horizontal distance from the volume's centre to the AOI is compared with the radius. `region` volumes are tested exactly.

## Authentication

**Methods:**

| Method | Sent as |
|---|---|
| None (default) | nothing |
| Basic | user name and password |
| Bearer | `Authorization: Bearer <token>` |
| Custom header | one header name/value pair, e.g. `X-API-Key` |

**Scope.** Credentials are sent only to the **endpoint's origin** (scheme + host + port of the root tileset URL), to its child tilesets and content on that origin:
- Content on other origins is fetched without them.
- A redirect drops them unless it stays on that origin over HTTPS. They are added as unredirected headers plus a scoped redirect handler.
- They are never sent over plain HTTP, except to localhost.
- A URL containing `user:pass@` is refused.

**Storage.** Secrets are stored in `citydb/credentials` (the same session memory and OS keychain as the 3DCityDB password). The key is `3dtiles|<origin>|<method>[|header]`.
- The panel shows only the state: none, this session, or keychain. **Credentials…** opens a dialog whose fields are `SKIP_SAVE`.
- Nothing secret is in a scene or object property, the .blend, the load record, the text log or the export.
- Error texts are redacted.

**Cache.** The cache lives under `%LOCALAPPDATA%/city_modeler/tiles` (`$XDG_CACHE_HOME/...`; follows `CGML3_INDEX_CACHE_DIR`). It is per OS user.
- Public responses are stored under `public/`.
- Authenticated responses are stored under `auth-<hash>`, where the hash is PBKDF2 (100,000 rounds) of origin + method + secret with a random per-cache salt. Another credential or user never reads them.

## Adoption: Make City Object

The Edit panel shows the source id of a 3D Tiles mesh and an **Identity** choice (`scene.cgml3_tiles3d.adopt_identity`; the operator also takes `identity='SAME'|'NEW'`):

- **Same real-world building** (default): the source id becomes the `gml_id`, so that building can be updated (e.g. in 3DCityDB).
  - If the id is not persistent (made up) or not a valid `gml:id`, a new id is minted instead and the property says `NEW`.
  - If another city object already has that `gml_id`, the mesh is **not adopted** (identity conflict) and a warning names both.
- **New independent feature:** a new `UUID_…` gml:id. The source id stays in `tiles3d_source_id`.

Either way `tiles3d_source_id` and `tiles3d_uuid` stay, and `tiles3d_adoption` records the choice.

**From triangles to city-model geometry at adoption.** The loaded context mesh stays as delivered. Make City Object turns an adopted mesh into polygons and surfaces the way official LoD2/LoD3 data has them:

1. `_clean`: weld (1 mm), dissolve degenerate edges and faces, delete slivers (`_drop_slivers`: area ≤ 1e-5 m² or thinner than 1 mm, height = 2·area / longest edge; three nearly collinear corners keep long edges, so dissolving alone leaves them), merge coplanar triangles up to `PLANAR_ANGLE_DEG` = 0.1°. The Hamburg LoD3 tiles carry such triangles: before this step the writers refused 5 of 12 buildings at one test point ("exterior ring is degenerate (zero area)"), ModelTyper crashed on their zero-length normals, and CityDoctor called the thin ones GE_R_SELF_INTERSECTION ("point touches edge").
2. ModelTyper assigns the classes. A "wall" facing down (horizontal, or more than 30° from vertical) becomes GroundSurface at the bottom of the building and OuterCeilingSurface above (undersides of overhangs); a horizontal one facing up becomes RoofSurface. Before, the downward ones stayed walls (CityDoctor SE_BS_NOT_WALL) and an upward face at the bottom became ground (SE_BS_NOT_GROUND).
3. `group_surfaces`: faces of one class whose every corner lies within 5 mm of one plane and whose normal is within 0.5° of it form **one boundary surface** (a facade is one WallSurface even where T-junctions split it; CityDoctor SE_BS_UNFRAGMENTED flags polygons of one surface more than ~1° apart). Each surface gets a copy of its class material with `con_surface_id`, `gml_multisurface_id` and `is_multisurface_member`, which is how the writers group polygons. The edges inside a surface are dissolved, so its triangles become polygons that stay planar within 5 mm. A ring that runs back over itself or whose corner comes within 1 mm of another of its edges is triangulated again, and the slivers are dropped.

The merge angle was measured on 12 Hamburg buildings: 0.1° halves the faces without a new finding, 0.5° already makes non-planar polygons (> 1 cm).

**Measured** (Hamburg LoD3, Area1, `scripts/headless/eval_3dt_real_roundtrip.py` against the official LoD3 CityGML of the same buildings):

| | Official CityGML | Before (one polygon and one surface per triangle) | Now |
|---|---|---|---|
| 12 buildings: polygons | 2,822 | 8,843 | 3,584 |
| 12 buildings: CityGML 3.0 file | 3.2 MB | 12 MB | about 4 MB |
| 9 buildings (second point): polygons | 4,015 | – | 4,611 |
| City Modeler checks (1 cm planarity, ring self-intersection, closed shell) | 12 open shells / 22 non-planar (12 buildings) | export refused | open shells only (`CGML_SHELL_OPEN`: written without a Solid) |
| CityDoctor 3.17.2 (12 / 9 buildings) | 112 / 46 findings (72 / 33 SE_BS_UNFRAGMENTED, 24 / 5 non-planar, 8 / 4 not closed, …) | – | **0 / 0** (shell checks do not apply: no Solid) |
| Placement (bbox vs official envelope) | – | – | 0.000 m |
| 55 buildings (100 m): Make City Object / CityGML 3.0 / CityJSON | – | 29 s / not finished after 25 min / – | 30 s / 33 s / 38 s |

CityDoctor runs as part of the script when `CITYDOCTOR_VALIDATE_SH` points at `tools\citydoctor\validate.cmd`.

There are more surfaces than in the official data (about 230 per building against 38): dormers and chimneys are BuildingInstallations there, and ModelTyper has no installation concept, so their faces become Wall/Roof surfaces of their own planes.

The 25-minute export came from the CityGML 3.0 writer: the interior-ring merge and `_canonicalize_poly_group_ring_ids` ran inside the per-face loop (quadratic). They now run once per object, as in the 2.0 writer.

**Before every export** (CityGML file, CityJSON, 3DCityDB commit: all go through `export_scope.validate_scope`), `identity_conflicts` looks for top-level features that share a `gml_id` where one of them came from 3D Tiles. Nothing is written then. Older duplicate cases without a 3D Tiles object are left as they were.

### Make City Object on the three reference buildings

`scripts/headless/eval_3dt01_make_city_object.py` (run with data outside the repo; not a regression test) loaded the Hamburg LoD3 tiles around `buildings_lod3_citygml_2_0.gml`. It adopted the three buildings with Make City Object and compared, area-weighted, ModelTyper's class per face with the class of the CityGML polygon that face lies in.

| Building | Faces (as loaded) | Agreement | Without installations | Faces (weld + planar) | Agreement | Without installations |
|---|---|---|---|---|---|---|
| DEHHALKAJ0000yAZ | 305 | 94.4 % | 97.6 % | 87 | 92.3 % | 97.6 % |
| DEHHALKAJ000179L | 130 | 97.9 % | 100 % | 51 | 97.9 % | 100 % |
| DEHHALKAJ0000zU7 | 289 | 97.9 % | 99.2 % | 120 | 87.2 % | 99.5 % |

**Where the classes differ:**
- **Installations:** faces of BuildingInstallations (dormers, balconies; 25–44 m² per building) become Wall/Roof by orientation. ModelTyper has no installation concept.
- **OuterCeilingSurface** (30 m²) becomes Wall.
- **Steep roof parts** (8–17 m²) become Wall.

**Weld + planar:** the lower totals come from merged faces whose centre lies outside every reference polygon (non-convex merged faces). That is a limit of the measurement, not a classification error: the comparison without installations stays at 97.6–100 %.

The tiles carry no surface semantics. The classes are **inferred**, not taken from the source. When the semantic CityGML of a building exists (LGV, 3DCityDB), load that instead for editing.

Raw numbers: `3d-tiles-poc/results/eval_make_city_object.json` (beside the repo).

## Geometry check

- **Check geometry** (on by default) runs `shared.geometry_checks.check_building` on every loaded building. Every face counts as one polygon of one surface, so the same codes appear as in Check Geometry: `CGML_SHELL_OPEN`, `GE_R_SELF_INTERSECTION`, `GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE`.
- **Check Loaded Geometry** in the 3D Tiles panel checks the selected tile meshes again, for example after welding. It writes the text block `citygml_geometry_check`.
- After adoption, the regular **Edit → Geometry Findings → Check Geometry** and the repairs apply.
- On the real Hamburg tiles around the reference buildings, 49 of 54 buildings report `CGML_SHELL_OPEN` (information, not an error: the triangle set is not one closed shell, e.g. installations merged in with unshared edges); 5 are closed.

## Tests

| What | Where | How |
|---|---|---|
| Synthetic fixtures (no third-party data) | `scripts/tests/tiles3d_fixtures.py` | b3dm with RTC + ENU node matrix, external tileset with `box`, glb with `EXT_mesh_features` + `CESIUM_RTC`, cmpt, textured b3dm (PNG), ADD refinement, pnts, implicit tiling, far tile |
| Format, selection, placement, notes, textures, cap, geometry check, auth scoping, redirects, cache isolation, version invalidation, redaction | `scripts/tests/unit/test_3dt01_tiles3d.py` | pytest with numpy + pyproj (skipped without them) |
| Whole flow in Blender: load, placement < 1 mm, plain meshes, no duplicates, textures, weld/planar, export skip, adoption SAME/NEW/fallback/conflict, export conflict, Bearer over localhost, secret not in .blend / props / record, separate auth cache | `scripts/headless/test_3dt01_tiles3d_load.py` | `bash scripts/headless/run_regression.sh <out> test_3dt01_tiles3d_load.py` |

Hamburg data is not used in automated tests until the licence of the 3D Tiles service is confirmed.

## Limits of this phase

- Implicit tiling, i3dm, pnts, Draco and meshopt compression, KTX2 and binary batch-table strings are not read. They are reported. `EXT_structural_metadata` tables are read for STRING, SCALAR and ENUM columns (arrays, vectors, booleans, offset/scale columns and external schemas are reported); rows with one id value form one building and differing values are joined (basemap.de `surface`: "roof, wall").
- Endpoints are not stored in the preferences: the custom endpoint lives in the scene (without secrets).
- API keys passed as URL query parameters are not supported. Use a custom header.
- The cache has no size limit yet (one tileset folder is dropped when its version changes).
- Textured adoption loses the texture (see Textures).
