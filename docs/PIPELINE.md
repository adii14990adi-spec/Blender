# Pipeline reference

What each stage guarantees, the exact gates it enforces, and the checkpoint it
leaves behind. Anything a stage cannot guarantee is listed in
[LIMITATIONS.md](LIMITATIONS.md) instead of being silently ignored.

```
shell → shrinkwrap → weights → uv_material → export
```

`pipeline.STAGE_ORDER` is the single source of truth for that order.
`uv`/`material`/`materials` are *aliases* of `uv_material`, not extra stages:
the earlier pipeline ran that module twice, which duplicated UV layers and
re-applied the material.

## Inputs

| Input | Resolved by | Notes |
| --- | --- | --- |
| Body variant | `assets/base_body/manifest.json` | `male` → `base_body_Male.blend`, `female` → `base_body_Female.blend`. No `BASE_BODY.blend` fallback exists. |
| Outfit | `assets/outfits/outfits.json` | Region, coverage, offsets, thickness, colours, texture slots. |
| Textures | outfit `material.textures` | Reused when the file exists; otherwise generated deterministically and flagged `procedural`. |

Every input is validated (file magic, object names, axes, ranges) before a stage
runs; a bad input fails with a message naming the file, the object and the fix.

## Bring your own garment

Every stage takes a `--params` JSON object, and `shell` honours two keys that let
you skip the body-surface cut entirely:

```bash
python tools/run_headless.py --variant male --outfit jacket_urban_01 --stage shell \
  --params '{"garment_blend": "/abs/path/my_jacket.blend", "garment_object": "Jacket_Mesh"}'
```

* `garment_blend` — a `.blend` whose largest mesh becomes the garment. The object
  is renamed `CLOTH_Shell`, so the rest of the pipeline (fit, skinning, thickness,
  UVs, export) runs unchanged.
* `garment_object` — optional object name; omit it to take the largest mesh.
* `fit_supplied: false` keeps the mesh exactly where it is instead of projecting
  it onto the body surface.

A supplied mesh is rejected with the offending file and the list of available
objects when the file is missing, holds no mesh, has fewer than 8 vertices or is
still parented/linked to the body.

The supplied mesh goes through every later stage unchanged: fit, skinning,
thickness, UVs, export. It must be dense enough to absorb the fit — a 576-face
grid stretched over the body trips the p99 edge-distortion gate (0.62 > 0.50),
which is the gate doing its job. Give the stage a mesh with a density close to the
body's, or raise `p99_distortion`/`max_distortion` deliberately.

`--params` carries stage-local overrides for any stage, for example
`{"min_clearance": 0.005}` (validate), `{"weight_limit": 4}` (weights) or
`{"thickness": 0.002}` (shrinkwrap). They are intentionally *not* part of the
checkpoint signature: a parameter only changes the stage that consumes it, so an
upstream checkpoint stays valid and the affected stage simply rebuilds.

## Bring your own textures

A material's four slots (`base_color`, `normal`, `roughness`, `metallic`) are
ordinary file paths. When the file exists the pipeline uses it **verbatim** and
reports `provenance: "existing"`; procedural generation only fills the slots that
are missing. To make that strict, disable the fallback:

```json
"material": {
  "name": "MAT_Cloth_tactical_tee_01",
  "base_color": [0.170, 0.185, 0.100, 1.0],
  "roughness": 0.93,
  "textures": {
    "base_color": "assets/textures/tactical_tee_01/base_color.png",
    "normal":     "assets/textures/tactical_tee_01/normal.png",
    "roughness":  "assets/textures/tactical_tee_01/roughness.png",
    "metallic":   "assets/textures/tactical_tee_01/metallic.png"
  },
  "procedural": { "enabled": false }
}
```

With `enabled: false` a missing or misnamed map **fails the build**
(`missing texture maps for metallic and procedural generation is disabled; commit
real textures to …`) instead of being silently generated. Both tactical separates
ship this way; the generated ones in `assets/textures/<outfit>/` are gitignored
(the two committed sets are re-included in `.gitignore`).

### `tools/bake_textures.py`

Small, dependency-free (numpy only) baker used for those committed sets:

```bash
# synthesise a tileable weave from a palette + describe the weave
python tools/bake_textures.py --outfit tactical_tee_01 \
  --palette 0.170,0.185,0.100 --weave twill --cells 512 \
  --roughness 0.93 --normal-strength 0.30 --detail-resolution 512

# or derive normal/roughness/metallic from a map you supply, leaving it untouched
python tools/bake_textures.py --outfit tactical_tee_01 \
  --from assets/textures/tactical_tee_01/base_color.png --derive-only
```

* weaves: `twill`, `plain`, `ripstop`; every field is periodic, so the maps tile.
* `--detail-resolution` (default 512) keeps the normal/roughness/metallic maps
  small — a 1024 normal map alone doubles the GLB.
* `--encode linear` (default) matches the pipeline's own generator; `--encode
  srgb` writes a standards-compliant sRGB albedo.
* `textures.json` next to the maps records palette, weave, seed and resolution.

Usable maps must clear the texture gate: `base_color` mean > 0.01 **and**
std > 0.002, `normal` ≈ (0.5, 0.5, 1.0) with mean[2] > 0.5 and mean[0]/mean[1] >
0.2, `roughness` not all-zero (`metallic` may be constant).

## Multi-piece outfits

An outfit is either one garment (`jacket_urban_01`, `parka_urban_01`) or a
**loadout** built from several pieces in a single pass
(`tactical_loadout_01`: tee + cargo trousers + duty belt + boots, plus eleven
hard details). The schema lives in `assets/outfits/outfits.json` and is
versioned (`schema_version: 3`); an outfit without a `pieces` key keeps working
exactly as before — it resolves to one piece called `main` with the old
material names and texture paths, which is what keeps the historical builds
byte-comparable.

```json
{
  "display_name": "Tactical Loadout 01",
  "region": "MULTI",
  "garment_type": "loadout",
  "defaults": { "offset": { "default": 0.011, "hem_extra": 0.006 }, "thickness": 0.005 },
  "pieces": {
    "tee":   { "region": "UPPER_BODY", "coverage": { "top": 0.183, "bottom": 0.462 },
               "sleeves": { "length": 0.28, "cuff_inset": 0.92 },
               "opening": "closed", "thickness": 0.0035,
               "material": { "name": "MAT_Cloth_tactical_tee", "…": "…" } },
    "cargo": { "region": "LOWER_BODY", "coverage": { "top": 0.462, "bottom": 0.925 },
               "fit_mode": "shell", "offset": { "default": 0.012 } },
    "boots": { "region": "FOOTWEAR", "coverage": { "top": 0.885, "bottom": 0.997 },
               "fit_mode": "shell" }
  },
  "materials": { "gear": { "name": "MAT_Cloth_tactical_gear", "…": "…" } },
  "details": [
    { "id": "pouch_left", "anchor": "waist", "side": "left", "face": "outer",
      "size": [0.075, 0.052, 0.115], "gap": 0.018, "z_offset": -0.018,
      "rounding": 0.22, "material": "gear" }
  ]
}
```

Piece fields (all optional except `region`):

| Field | Meaning |
| --- | --- |
| `region` | `UPPER_BODY`, `LOWER_BODY`, `ACCESSORY` or `FOOTWEAR` — decides which body bands and cuts apply. |
| `coverage` | `{top, bottom}` as a fraction of body height from the head down (0 = head, 1 = feet). |
| `sleeves` | `{length, cuff_inset}` for the sleeve bisect (omit for a piece with no sleeves, e.g. trousers or boots). |
| `opening` | `front` cuts a vertical strip out of the chest (the jackets); `closed` (default) leaves the panel whole, which is what the tee uses. |
| `offset` | Standoff ramp (`default` + `hem_extra` / `collar_extra` / `sleeve_extra`). |
| `thickness` | Solidify thickness applied after the fit. |
| `fit_mode` | `surface` (re-project onto the body) or `shell` (measure only — used where a leg/arm tube cannot be re-projected without collapsing). Works for single-garment outfits too (`tactical_cargo_01` uses it). |
| `fit_params` | `iterations` / `relax_iterations` overrides for `surface` pieces. |
| `material` | One material per piece: `name`, `base_color`, `roughness`, `metallic`, `normal_strength`, `textures{base_color,normal,roughness,metallic}`, optional `procedural` settings. Texture paths default to `<texture_dir>/<piece>_<slot>.png`. |

Detail fields: `id`, `anchor` (`waist`, `hip`, `knee`, `chest`, `ankle`, …),
`side` (`left`/`right`/`center`/`both`), `face` (`front`/`back`/`outer`),
`size` (w, d, h in metres), `gap` (standoff off the surface),
`z_offset`, `x_range` (fraction of the half-span, mirrored on the right side),
`rounding` (bevel), `tilt_deg`, `material` (a piece key or a standalone
top-level `materials` entry) and the optional `source` / `hardware` pair
described below. Placement uses the **real surface normal** from a
nearest-point query with the vertical component removed, so an off-centre anchor
(a pouch on one hip) never tilts sideways.

### Hard-surface details (Sculta)

A detail's `source` chooses how its geometry is built:

| `source` | Geometry | Built by |
| --- | --- | --- |
| `box` (default) | a beveled box, `size` deep, rounded by `rounding` | `bmesh` inside the `shell` stage |
| `hardware` | the named part in `assets/hardware/<hardware>.sculta` | [Sculta](https://github.com/wrong-nebula/sculta), then imported |

```json
{ "id": "pouch_left", "anchor": "waist", "side": "left", "face": "outer",
  "size": [0.075, 0.052, 0.115], "gap": 0.018, "rounding": 0.22,
  "source": "hardware", "hardware": "pouch_molle", "material": "gear" }
```

Only **geometry** comes from the part. The anchor, side, face, `gap`, tilt and
material slot are still resolved by the `shell` stage exactly as for a box, so
the two kinds of detail mix freely in one outfit. Two consequences a reader
should know:

* `size` still drives *where* the part is anchored and how much room it needs,
  but a part is as deep as its own source says (a lid overhang, a knee-pad
  dome). The part is therefore **seated by its own rearmost vertex** at `gap`
  from the body rather than by `size[1]`; `position` in the stage report is the
  placed object origin, not the box centre.
* `rounding` is unused by a hardware part — the bevel is in the source.

The parts are plain text in git, authored in millimetres, one part per file,
centred on their own origin with **-Y as the mounting face**:

```
assets/hardware/pouch_molle.sculta
assets/hardware/buckle_side_release.sculta
assets/hardware/knee_pad_hardshell.sculta
assets/hardware/holster_shell.sculta
```

```python
units("mm")
body = box(75, 52, 115) | bevel(vertical, 9, segs=3)
lid  = box(79, 56, 20) | bevel(vertical, 8, segs=3) | move(0, 0, 47)
pouch = body | add(lid) | cut(cyl(4, 10), at=[(0, 0, -57)])
pouch
```

**Requirements.** The `shell` stage shells out to the `sculta-3d` npm package
(WASM — no Rust toolchain, no GPU):

```bash
npm install sculta-3d     # already in package.json
```

Built GLBs land in `outputs/_hardware/<part>.glb` (gitignored) with a
`<part>.glb.json` sidecar holding the kernel's invariants, and are reused on
later runs unless `{"hardware_rebuild": true}` is passed. Every part is
evaluated with `--strict`, and a part that is not watertight manifold fails the
build — there is no silent fallback to a box. If the CLI is genuinely missing
(node absent, package not installed), the stage **fails with the install
command** unless you pass `{"hardware_allow_missing": true}`, which is the
explicit opt-in to build the old beveled boxes instead.

![Loadout with Sculta hardware details](screenshots/loadout_hardware_sculta.png)

The stage report records what happened per detail, so a build never claims
hardware it did not produce:

```json
"hardware": { "bridge": { "available": true, "cli": "…/node_modules/sculta-3d/bin/sculta.mjs" },
              "built": 8, "boxes": 3, "output_dir": "…/outputs/_hardware" },
"details": [ { "id": "pouch_left", "source": "hardware", "hardware": {
                 "part": "pouch_molle",
                 "kernel": { "watertight": true, "non_manifold_edges": 0, "boundary_edges": 0,
                             "degenerate_faces": 0, "verts": 208, "faces": 412,
                             "size_mm": [79.0, 56.0, 115.0] } } } ]
```

Sculta is GPL-3.0-or-later. It is used here as a build-time CLI that turns a
text source into a GLB; the pipeline ships no Sculta code and links nothing
against it, but check that against your own distribution model before shipping.

What the stages do with a loadout:

* **shell** cuts every piece in one pass (`CLOTH_Shell`, then
  `CLOTH_Shell__<piece>`), builds each detail — a beveled box or a Sculta
  hardware part, per its `source` — as `CLOTH_Detail__<id>`, and records the
  plan in the object's custom properties.
* **shrinkwrap** fits each piece with its own parameters, `shell`-mode pieces
  are measured only (and report `skipped_projection`), then everything is joined
  into one `CLOTH_Shell` with one material slot per piece/detail material — the
  rest of the pipeline (weights, UVs, export) is unchanged.
* **uv_material** keeps the slot order from the join and builds one textured
  material per slot, generating a per-piece texture set only when the files are
  missing. Near-black webbing fails the texture-variance gate, so those palettes
  carry a deliberately raised base colour (brighten it in
  `assets/outfits/outfits.json` and delete `assets/textures/<outfit>/` to
  regenerate).
* **export** writes the same single skinned GLB/FBX: six materials, 18 packed
  maps, and 15 792 triangles (male) / 16 008 (female) with box details — the
  eight Sculta hardware parts add ~3 700 triangles (19 524 male, 3.4 MB GLB).

## Stage 0 — `shell`

Cuts a garment panel out of the body itself, then offsets it off the surface.

* Locates the body mesh from the manifest (`body_object`) and normalises the
  scene to +Z up / −Y forward using the declared source axes.
* Derives landmarks (height, shoulder width, arm radius, wrist, hips) from the
  actual vertex cloud, not from constants.
* Bisects the body with six planes (hem, collar, two sleeve cuts, front
  opening) => panel faces, then removes the front-opening strip and dissolves
  the sub-millimetre slivers the bisects leave behind.
* Offsets every vertex along its nearest-surface normal with a coverage ramp
  (`offset.default` + `hem_extra` / `collar_extra` / `sleeve_extra`).
* Tags hem, collar and cuff vertices in the `UN_SHRINK` helper group (a 4 mm
  band) so the fit cannot pull the edges in. The group is a helper only — it is
  never a deform influence.

For a loadout the same bisects run once per piece against that piece's region
and coverage; details are appended afterwards as separate objects. Nothing is
merged here — merging is the shrinkwrap stage's job, so each piece can be fitted
with its own parameters first.

**Gate:** garment face count ≥ `MIN_GARMENT_FACES` and *different* from the
body's face count (a copy of the body is not a garment).
**Checkpoint:** `outputs/<variant>/<outfit>/00_garment.blend`
**Not yet applied:** thickness. A double-walled shell cannot be shrinkwrapped —
both walls project onto the same offset surface and the edge distortion explodes
(previously 11–18×). Thickness is applied in the next stage, after the fit.

## Stage 1 — `shrinkwrap`

Projects the panel onto the body with a *push-out-only* rule, then applies
thickness.

* Nearest-surface projection to `nearest_point + normal * offset`, where the
  offset follows the same ramp as the shell stage.
* The displacement **field** is Laplacian-smoothed (6 iterations, factor 0.5)
  and re-projected, which removes the local spikes a per-vertex projection
  leaves on concave regions.
* A clearance pass pushes any vertex that is still closer than the target
  distance back out.
* `repair_and_solidify`: weld, drop loose verts, split pinch vertices, recalc
  normals, then Solidify (`offset=1.0`, `use_even_offset=False`, `use_rim`) so
  the fitted surface stays the *outer* one. Sliver faces are dissolved and the
  result is kept only if the shell stays closed.

With several pieces the stage dispatches per piece: `surface` pieces are
projected as above, `shell` pieces are only measured (min/mean/max clearance
against the body) and keep the offset the shell stage gave them, because
projecting a closed leg tube onto the legs collapses it. Every piece is then
joined into `CLOTH_Shell` with its material slots preserved.

**Gates:** watertight (`boundary_edges == 0`, `non_manifold_edges == 0`),
positive volume, `min_clearance > 0`, no penetrating vertices, max edge
distortion ≤ 3.0 and p99 ≤ 0.5 (edges ≥ 3 mm; smaller edges are cut slivers and
their ratios are meaningless). Every gate reports *why* it failed and which
parameter to change.
**Checkpoint:** `01_fitted.blend`

## Stage 2 — `weights`

Binds the garment to the armature and transfers skin weights.

* Finds the armature (or builds a 21-bone procedural rig with bone-heat
  weighting when the body ships without one — the marketplace bodies do).
* Data Transfer from the body, nearest-face interpolation, limited to 4
  influences per vertex, strongest kept, then normalised.
* Falls back to nearest-bone weights per vertex (counted and reported in
  `verts_with_fallback`) rather than leaving a vertex unweighted.
* `UN_SHRINK` and any other helper group are excluded from the transfer.

**Gates:** at most 4 influences, no unweighted vertex, every vertex normalised
to 1.0, no helper group colliding with a bone name, an Armature modifier
pointing at the bound armature.
**Checkpoint:** `02_skinned.blend`

## Stage 3 — `uv_material`

Real unwrap + PBR material.

* Removes every existing UV layer, then Smart UV Project (angle-based unwrap
  with seams as a fallback) — never the old XY planar projection.
* Validates the layout: one layer only, no NaNs, nothing outside 0–1, no
  UV-degenerate face with real (> 1 mm²) 3D area, coverage ≥ 0.05.
* Builds a Principled BSDF with base colour, normal, roughness and metallic
  maps; the four images are packed into the `.blend`.
* Re-opens each image and checks it is not blank (a black base-colour or a flat
  normal map fails the stage — this is how the "textures exist but the asset is
  black" bug was caught).

**Checkpoint:** `03_material.blend`

## Stage 4 — `export`

Native exporters only (the hand-written GLB writer is gone).

* Triangulates the garment once (the glTF exporter cannot build tangents from
  n-gons) while preserving UVs and vertex groups.
* `bpy.ops.export_scene.fbx` with the garment **and** the armature selected,
  skins, embedded textures, Unity axes.
* `bpy.ops.export_scene.gltf` (`GLB`, skins, tangents, materials, images,
  animations, Y-up).
* Repairs zero-length tangents (reported, and a large number fails the export).
* Parses both files back: GLB must contain a skin, joints, UVs, normals,
  tangents, embedded images and ≤ 4 influences with normalised weights; FBX
  must contain a Skin deformer, one cluster per bone and UV/normal layers.
* Runs the Khronos glTF Validator when node + `gltf-validator` are installed;
  any error fails the stage.

**Checkpoint:** `04_final.blend`, plus `<outfit>_Modular.fbx` and
`<outfit>_Modular.glb`.

## Checkpoints and staleness

`outputs/<variant>/<outfit>/run_index.json` records, per stage, the checkpoint
path, its size and mtime, the signature and the parameters. A checkpoint only
counts as *fresh* if the file still exists with the recorded size and mtime.
`--stage X` resumes from the newest fresh upstream checkpoint; running a stage
invalidates everything downstream, so a stale `03_material.blend` can never be
exported as if it were new. `--stage full` clears the index first.

## Validation stage

`--stage validate` runs `preflight`, `weights_check`, `topology_check`,
`uv_check` and `export_check` against the newest checkpoint without writing a
new one. It is the PR gate. `uv_check` walks **every** material slot (a
loadout has six), so a piece whose texture graph is broken fails even when the
first slot is fine.
