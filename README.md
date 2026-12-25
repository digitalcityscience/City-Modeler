# City Modeler for Blender

**City Modeler** is a Blender add-on for modelling semantic 3D city models: draw and edit buildings, give their surfaces and parts meaning, and keep them in sync with a **3DCityDB 5.x** database. Files are read and written as **CityGML 2.0 / 3.0** and **CityJSON 2.0** (CityJSON 1.1 and CityJSONSeq are read as well).
Developed and maintained by [Mehmet Akif Ortak](https://github.com/orttak) as part of research work at **HafenCity University Hamburg (HCU)** within the **Next Generation City Network (NGCN)** project.

## Features

- CityGML 2.0 and 3.0 import/export (`.gml`, `.xml`) with textures, materials and semantics
- CityJSON 2.0 / 1.1 and CityJSONSeq open (`.city.json`, `.city.jsonl`); export as CityJSON 2.0 or CityJSONSeq; changes can be saved back into the CityJSON file they came from (see [File formats](#file-formats-how-citygml-and-cityjson-are-handled))
- Large files open as a preview first: outlines only, pick the buildings you need, then load them
- 3DCityDB 5.x import/export via the bundled `citydb-tool` (3DCityDB 4.x is not supported)
- Context buildings from OGC 3D Tiles endpoints (Hamburg LoD3 by default, any other URL, optional authentication) as plain meshes around a building; Make City Object adopts one (see [3D Tiles](#3d-tiles-context-buildings))
- Drawing tools for buildings: footprint and height, roofs (AdV roof types), windows, doors, balconies, chimneys, Copy / Paste
- Semantics: assign surface classes (roof, wall, ground …), attribute card with code lists, building parts and installations
- Focus: Building, Transportation (road, railway, track, square) and CityFurniture. Interiors and the other modules are 3DCityDB 5.x work
- Filters (BBox, GML-ID, LoD, feature type), XSD validation, geometry check with a findings list and repairs, optional CityDoctor check
- Headless CLI operation (`scripts/headless/`)

## Requirements

- Blender 5.0+
- Windows, Linux (x86_64) or macOS
- For 3DCityDB only:
  - a running **3DCityDB 5.x** database (PostgreSQL/PostGIS), see the [3DCityDB documentation](https://docs.3dcitydb.org/)
  - **Java 17+** for the bundled `citydb-tool` (found through `JAVA_HOME` or `PATH`), or **Docker** instead: tick **use Docker** in the add-on preferences
- Python 3 and Blender on the `PATH`, only to build the ZIP from source

File import/export and the drawing tools need nothing else; all Python packages ship inside the ZIP. On Linux the database password is not kept in a keychain: enter it per session or use `~/.pgpass`.

## Installation

1. Get the extension ZIP (it contains `blender_manifest.toml` and `wheels/`). There is no public release download yet, so build it from the source folder:

   ```bash
   python scripts/fetch_deps.py --python-only
   blender --command extension build --source-dir . --output-filepath city_modeler.zip
   ```

   The first command downloads the Python wheels into `wheels/` (not in git).
2. In Blender: **Edit → Preferences → Add-ons**, open the **⌄** menu at the top right, choose **Install from Disk…** and select the ZIP. Dragging the ZIP into the Blender window works too.
3. Enable **City Modeler**. It has two places:
   - **Top strip (geometry):** the row above the 3D view holds everything that draws or changes geometry. New Building, From Footprint, Roof, Edit Facade, Window, Door, Balcony, Chimney, Copy / Paste and Face Wall.
   - **Right panel (semantics and data):** the Properties editor's **Tool** tab (the first tab, above Render). The 3D viewport sidebar (`N`) only has a note that points there. It holds what things mean and where they go. Surface classes, the attribute card with code lists, functions and classes, file, 3DCityDB and online sources, checks and repairs, export and commit.

## Quick start

- **Open:** *File → Import → City Model: Pick Buildings…* or *Whole File…*, the **Open** tab, or drag the file into the viewport. The same entries open CityJSON (`.city.json`) and CityJSONSeq (`.city.jsonl`): the file content decides the reader, not the menu name or the extension.
- **Export:** *File → Export → CityGML*, *CityJSON*, or **Save → File**: pick the **Format** (CityGML 3.0 / 2.0, CityJSON 2.0, CityJSONSeq), then export. It writes the selected buildings, or the whole scene when nothing is selected; the line above the button says which. A scene opened from a CityJSON file also shows **Save into <file>**.
- **Database:** **Open → Database**: connect, pick a city model, load buildings. Blender is a working copy; **Save → Database → Commit** writes your new, changed and deleted buildings to the database. It refuses to replace a building somebody else has saved a newer version of. It cannot see a building that was changed in place, with an SQL `UPDATE` of its rows instead of a new version: such a change is overwritten without a word (it stays in the old version).
- **Panels:** the right panel has four tabs. **Open** (choose the source: File, Database or Online), **Edit** (selection, semantics, attributes), **Check** (find geometry problems, repair them, review changes) and **Save** (choose the target: File or Database).

## File formats: how CityGML and CityJSON are handled

### One model inside

Every source ends up in the same internal model, the CityGML 3.0 feature tree. A CityGML 2.0 file, a CityGML 3.0 file, a CityJSON file and a 3DCityDB city model all become the same Blender objects with the same semantics and attribute card. Editing, checking and the 3DCityDB commit do not depend on where a building came from.

- **CityGML 2.0 / 3.0** is read and written directly, including appearances (textures, materials).
- **CityJSON** is read into the same tree a CityGML 3.0 file gives. It is written by first running the CityGML 3.0 writer with its usual rules (scope, export defaults, checks), reading that result back and converting it to CityJSON 2.0. Both formats therefore follow the same export rules.

### Opening

- **Small files open completely.** A file of 20 MB or more, or with more than 30 buildings, opens as a **preview** first: only the outlines are drawn, you pick the buildings you need and load those. Both thresholds can be changed in the add-on preferences.
- **CityJSONSeq always opens as a preview** and is read line by line, never as a whole.
- Opening and deleting large files again and again makes Blender's memory grow: its undo history keeps every opened state (75 to 160 MB per round for 300 buildings with 3,900 surfaces, until the 32 undo steps are used up). The limits are in **Edit → Preferences → System → Memory & Limits** (Undo Steps, Undo Memory Limit); opening a new file (**File → New**) empties the history.
- Loading a whole file stops at 200 MB. Larger data belongs in 3DCityDB 5.x: import it there and load the part you need with **Open → Database**.
- **One LoD per load.** CityGML loads LoD2 by default. CityJSON keeps its LoD text ("2.2"); the default is the highest LoD2. A building without the chosen LoD is skipped and counted in the summary, never filled from another LoD.

### Coordinates: CRS and scene origin

- The CRS comes from `srsName` (CityGML) or `metadata.referenceSystem` (CityJSON). The accepted spellings (EPSG, OGC URN/URL, compound CRS, AdV URNs) are listed in [shared/CRS_SUPPORT.md](shared/CRS_SUPPORT.md). Nothing is reprojected.
- Blender stores vertices as 32-bit floats, which lose precision at real-world coordinates such as UTM values in the millions of metres. The add-on therefore shifts the data near Blender's 0,0,0 by the **scene origin**: the centre of the first file's extent rounded to 100 m, with Z at its lowest point. The CRS and origin are kept on the World and shown in the right panel (the CRS at the top, the origin in **Open → Scene Origin & Alignment**). Export and commit add the origin back, so files and the database always receive the real CRS coordinates.
- A second file in the same CRS uses the same origin, so the two line up. While city objects are loaded, a file or city model in another CRS is refused: start a new Blender file (*File → New*) for it.
- When everything is closed or deleted, the old CRS and origin are forgotten and the next file sets its own. The exception is **Open → Scene Origin & Alignment → Set Origin Before Opening**: an origin set there is kept until *File → New*. Use it to line the city model up with data that is already shifted, such as a point cloud's Global Shift.
- Other data (point cloud, shapefile, mesh) is moved onto the city model with **Align Selected to City Model**. For point clouds opened with Point Cloud IO it reads their shift by itself; for other data you enter the shift that data was imported with.

### Saving

- **CityGML:** 3.0 or 2.0, chosen as **Format** in **Save → File** (or in the export dialog).
- **CityJSON:** **Save → File**, **Format** CityJSON 2.0 or CityJSONSeq, then **Export**, with these options:
  - **Scope:** the whole scene, the selection, or a list of GML ids.
  - **CityJSONSeq:** a header line, then one feature per line.
  - **Vertex Precision:** 3 decimals = 1 mm by default.
- **Official check:** every written CityJSON file is checked with [cjval](https://github.com/cityjson/cjval), the CityJSON validator of TU Delft (MIT). It ships with the add-on; the result is shown in the **Save** tab. It checks the format, not the geometry. Included for Windows and Linux (x64); on macOS for now, and for files that use a CityJSON Extension, the tab says "not run".
- **Save into the source CityJSON file:** writes only what changed back into the file: changed, new and deleted buildings. Everything else stays exactly as it was in the file, including other city objects, other LoDs, metadata, extensions and geometry templates. The result is checked, written to a temporary file and only then renamed over the source, and only if the source was not changed on disk in the meantime. This works for buildings only.
- **3DCityDB:** **Save → Database → Commit** writes new, changed and deleted buildings, whichever format they were opened from.

### What CityJSON covers

- **Read and written:** Building, BuildingPart, BuildingInstallation, their semantic surfaces and Window/Door; Road, Railway and TransportSquare with TrafficArea / AuxiliaryTrafficArea (the CityJSON core profile); CityFurniture, including `GeometryInstance` templates.
- **Core profile limits:** CityJSON core has no Section, Intersection, TrafficSpace or AuxiliaryTrafficSpace. Their polygons are written into their road's geometry and counted in the export summary. A Track has no core type and is not written.
- **Not read or written yet:**
  - CityJSON textures and materials. When you save into the source file, a building you changed loses its appearance; untouched buildings keep theirs.
  - Extension types (`+Type`). Save into the source file keeps them untouched.
- **Not loaded:** interiors (rooms, storeys, units, furniture) and other modules (Bridge, Tunnel, Relief, LandUse, WaterBody, Vegetation, Generic). They are counted in the summary; use 3DCityDB 5.x for them.
- **IDs:** an id that is a valid `gml:id` (for example `B.1` or `NL.IMBAG.Pand.0503100000000010`) is kept as it is. An id that is not valid (it starts with a digit, or contains a blank or `:`) gets a stable `gml:id`. Its original id is kept and written back on CityJSON export.

## 3D Tiles (context buildings)

**Open → Online → 3D Tiles** loads the buildings of an OGC 3D Tiles endpoint around the selection, the 3D cursor or a lon/lat point (buffer 100 m by default). They load whole, never clipped, as plain meshes placed on the scene origin.

- **Source:** the default is Hamburg LoD3 (`https://www.daten-hamburg.de/gdi3d/datasource-data/LoD3_untexturiert/tileset.json`). Any other `tileset.json` URL can be entered; each source says how its coordinates and heights are to be read.
- **Not exported:** plain meshes are not exported. **Edit → Make City Object** adopts one, either as the *same* real-world building (its source id becomes the `gml:id`) or as a *new* feature.
- **Duplicates and conflicts:** a building that is already in the scene is not loaded again. Two features with one `gml:id` stop the export.
- **Options:** textures, weld / merge coplanar triangles and a geometry check are options. Unsupported tileset parts (implicit tiling, point clouds, Draco …) are listed in the report.
- **Authentication:** Basic, Bearer token or a custom header. Credentials go only to the endpoint's own host over HTTPS. They are kept in the session or the system keychain, never in the .blend.

Details: [docs/3D_TILES_SOURCE.md](docs/3D_TILES_SOURCE.md).

## Checking and repairing geometry

**Check → Check Geometry** checks the buildings and lists one row per finding:

- **Not planar:** with its distance from the plane, in mm.
- **Ring crosses itself.**
- **Window/door without hole.**
- **Shell not closed** and **Shell open (no solid):** with the number of open edges and T-junctions.
- **CityDoctor results:** also listed when [CityDoctor](#citydoctor-optional-geometry-validation) is set up.

Pressing a row opens Edit Mode on that building, selects the faces concerned (or the vertices of an open edge) and frames the view. The viewport draws the findings: red rings for polygons, yellow lines for open edges. A toggle on the panel turns this drawing off. Rows for non-planar polygons, bent surfaces and open shells have a **Fix** button that repairs that kind of problem on the building and checks it again. **Check → Repairs** runs one repair on the selected buildings, or on all of them, and asks first:

- **Redraw Broken Faces**: what an operator does with a broken building. It deletes polygons that cannot be saved by moving corners (a needle whose ring touches itself, a polygon bent more than 5 cm) and the triangle fans of earlier automatic closures, and draws them again as planar polygons on the same outline, keeping the surface type. Flipped polygons are turned. A skew hole gets one polygon on the plane that holds most of its corners (a stair-house roof between stepped walls) plus small planar polygons for the corners off that plane; no corner moves. A polygon holding a window or door is never deleted, it is flattened.
- **Fix Planarity** (non-planar): the polygon's corners move onto its best-fit plane; neighbours and the window/door sitting in it move with them.
- **Split Bent Surfaces** (CityDoctor `SE_BS_UNFRAGMENTED`, not safe): one surface per direction.
- **Close Open Shell** (`GE_S_NOT_CLOSED`): removes duplicate faces, merges corners that two surfaces wrote a few mm apart, welds T-junctions, then fills every remaining hole (under a dormer or balcony, a missing ground face, a gap between roof parts) with planar `ClosureSurface` polygons (a `GroundSurface` for a face-down loop at the lowest level), so the solid is watertight. *Weld T-Junctions* does only the weld. What it cannot close it names: edges used twice in one direction (overlapping or flipped polygons) and chains that do not close.
- **Fit Opening to Wall Hole** / **Fit Wall Hole to Opening**: when a window or door no longer matches the hole in its wall, moves the opening or cuts the hole again. Works on the selection and does not ask.
- Not repaired, only listed: polygons crossing each other (`GE_S_SELF_INTERSECTION`), non-manifold edges and vertices, holes that touch (`GE_P_INTERIOR_DISCONNECTED`, `GE_P_INTERSECTING_RINGS`).

Every finding row has a **?** button: what the finding means, where it usually comes from, which button repairs it, or what to do by hand (`shared/finding_catalog.json`). Every failed command is written to an error journal (`<Blender config>/city_modeler/error_journal.jsonl`, paths removed); **Report Problem** (**Check → Help and AI Agents**) lists it and opens a pre-filled GitHub issue for the latest error, which you check and submit yourself. Agents: see `AGENTS.md`.

The export merges corners closer than 0.1 mm (option **Merge coincident corners** in Export Options): the meshes hold float32 coordinates, so two polygons that share a corner differ in the 6th decimal, which CityDoctor and val3dity read as an open edge.

## Drawing a building

Geometry is drawn in the row above the 3D view; meanings (classes, attributes, code lists) are set in the right panel.

1. **New Building** (footprint, then height) or **From Footprint**; **Roof** opens a gallery of roof types.
2. **Edit Facade** opens Edit Mode on the building. Select one wall face, then use **Window**, **Door**, **Balcony** or **Chimney**: drag on the selected face to place it (a chimney: drag width and depth on a roof face, then its height).
3. Each of the four tools has a small arrow beside it with its **types** and a search box: pick the type first, type a few letters to filter, the tool starts at once.
4. In Edit Facade the keys **1 Window, 2 Door, 3 Balcony, 4 Chimney** start the tools. On city objects they replace Blender's 1 / 2 / 3 vertex / edge / face keys; use the select-mode buttons in the header there.
5. **Copy** (Object Mode) and **Paste** (Edit Facade) repeat a window, door, balcony or chimney. **Face Wall** (Shift+F) turns the view to the selected wall; **Auto** does it for you.

New roofs get the importer's fallback roof colour, so drawn roofs and database roofs without their own appearance look alike.

## CityDoctor (optional geometry validation)

The **CityDoctor** button in **Check → More Checks** validates what an export writes with [CityDoctor2](https://transfer.hft-stuttgart.de/gitlab/citydoctor/citydoctor2) (HFT Stuttgart). CityDoctor is not part of the add-on, so until you set it up the button reads **Set Up CityDoctor…** and shows the same steps inside Blender.

1. Open the [CityDoctorValidation downloads](https://transfer.hft-stuttgart.de/gitlab/citydoctor/citydoctorreleases/-/tree/master/CityDoctorValidation), open the folder of the newest version and download the zip for your system. Java is inside these zips; nothing else has to be installed.
2. Unzip it.
3. In Blender press **Set Up CityDoctor…** (or open *Preferences → Add-ons → City Modeler*) and set **Path** to the start script in the unzipped folder.

| System | Download | Unzip to (example) | Path to set |
| --- | --- | --- | --- |
| Windows | `CityDoctorValidation-<version>-win.zip` | `C:\CityDoctor` | `C:\CityDoctor\start.bat` |
| Linux | `CityDoctorValidation-<version>-lin.zip` | `~/CityDoctor` | `~/CityDoctor/start.sh` |
| macOS | `CityDoctorValidation-<version>-mac.zip` | `~/CityDoctor` | `~/CityDoctor/start.sh` |

- The folder itself works as the path too. The add-on does not run `start.bat` / `start.sh` (they validate a sample file); it starts the Java in `runtime/` with the jars in `app/` and its own check configuration. A `config.yml` in that folder replaces the configuration.
- `CityDoctorValidation-<version>-no-runtime.zip` has no Java inside and needs Java 17+ on the `PATH`.
- macOS: if the system blocks the downloaded Java, run `xattr -dr com.apple.quarantine ~/CityDoctor` once. The macOS steps are not tested on a Mac yet.
- Your own command works as well: a script that takes one CityGML file and writes `<file>.citydoctor-report.xml` beside it. With an empty path the environment variable `CITYDOCTOR_VALIDATE_SH` is used.

## Credits

This add-on builds on the work of others:

- **CityGML Importer/Exporter** original implementation by **[Virtual City Systems](https://vc.systems/en/)** (virtualcitySYSTEMS), MIT License. This project is a continuation of that work.
- [3DCityDB](https://www.3dcitydb.org/) / `citydb-tool`, [lxml](https://lxml.de/), [pyproj](https://pyproj4.github.io/pyproj/).

## License

MIT — see [LICENSE.md](LICENSE.md). The original copyright notices are retained.
