"""Sculta hardware: the hard-detail source is a real CAD kernel, not a box.

Every assertion here is either free (manifest/CLI resolution, no Blender) or
gated on the ``sculta-3d`` npm package being installed, so the suite still runs
in a checkout that has only ever done ``npm ci`` for the frontend tests.

The point of these tests is that a ``source: "hardware"`` detail produces the
part the source describes — watertight, correctly sized in millimetres, and
placed with its back on the body — instead of the beveled box it replaced.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from bpy_scripts import config
from bpy_scripts.utils import sculta
from bpy_scripts.utils.paths import OUTPUTS_ROOT, REPO_ROOT

LOADOUT = "tactical_loadout_01"

pytestmark = [pytest.mark.unit]

#: Details in the loadout that come from assets/hardware/<part>.sculta.
HARDWARE_DETAILS = {
    "belt_buckle": "buckle_side_release",
    "holster_right": "holster_shell",
    "knee_pad_left": "knee_pad_hardshell",
    "knee_pad_right": "knee_pad_hardshell",
    "pouch_left": "pouch_molle",
    "pouch_right": "pouch_molle",
    "pouch_back_left": "pouch_molle",
    "pouch_back_right": "pouch_molle",
}

#: The source units; a part is authored in mm and exported in metres.
SOURCE_UNIT = "mm"


def _needs_cli():
    info = sculta.cli_info()
    reason = "sculta CLI unavailable: " + (info["install_hint"] or "install it")
    return pytest.mark.skipif(not info["available"], reason=reason)


def _loadout_details():
    settings = config.load_outfit(LOADOUT)
    return config.outfit_details(settings, config.outfit_pieces(settings))


# --------------------------------------------------------------------------- #
# manifest + CLI resolution (no Blender, no network)
# --------------------------------------------------------------------------- #
def test_loadout_hardware_details_declare_a_part_and_build_dirs():
    details = {detail["id"]: detail for detail in _loadout_details()}

    for detail_id, part in HARDWARE_DETAILS.items():
        detail = details[detail_id]
        assert detail["source"] == "hardware", detail_id
        assert detail["hardware"] == part, detail_id
        assert os.path.exists(os.path.join(sculta.parts_dir(), f"{part}.sculta")), (
            f"{part}.sculta is missing from {sculta.parts_dir()}"
        )

    # Details without a source keep the historical box: the change is opt-in.
    assert details["chest_patch"]["source"] == "box"
    assert details["chest_patch"]["hardware"] is None


def test_every_authored_part_is_committed_and_named_after_its_file():
    parts = sculta.available_parts()
    assert parts, f"no *.sculta sources in {sculta.parts_dir()}"
    for part in parts:
        resolved = sculta.resolve_part(part)
        assert os.path.basename(resolved.path) == f"{part}.sculta"
        # The contract every part follows: millimetre units, one exported part.
        assert 'units("mm")' in resolved.source, part


def test_hardware_source_requires_a_part_name(tmp_path):
    manifest = tmp_path / "outfits.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 4,
                "outfits": {
                    "nameless": {
                        "pieces": {"main": {"region": "UPPER_BODY"}},
                        "details": [{"id": "x", "anchor": "waist", "source": "hardware"}],
                    },
                    "bogus": {
                        "pieces": {"main": {"region": "UPPER_BODY"}},
                        "details": [
                            {"id": "y", "anchor": "waist", "source": "magic", "hardware": "p"}
                        ],
                    },
                },
            }
        )
    )
    for name, match in (("nameless", "names no"), ("bogus", "source")):
        settings = config.load_outfit(name, str(manifest))
        with pytest.raises(config.ConfigError, match=match):
            config.outfit_details(settings, config.outfit_pieces(settings))


def test_missing_part_source_fails_with_the_available_parts():
    with pytest.raises(sculta.ScultaError, match="available parts"):
        sculta.resolve_part("definitely_not_a_part")


def test_part_ids_cannot_escape_the_hardware_directory():
    for bad in ("../etc/passwd", "a/b", ".hidden"):
        with pytest.raises(sculta.ScultaError, match="invalid sculta part id"):
            sculta.resolve_part(bad)


# --------------------------------------------------------------------------- #
# the kernel itself
# --------------------------------------------------------------------------- #
@_needs_cli()
@pytest.mark.parametrize("part", sorted(set(HARDWARE_DETAILS.values())))
def test_part_builds_watertight_at_the_authored_size(part, tmp_path):
    built = sculta.build_part(part, str(tmp_path), force=True)

    assert built.glb and os.path.exists(built.glb)
    assert os.path.getsize(built.glb) >= sculta.MIN_EXPORT_BYTES
    kernel = built.observation
    assert kernel["watertight"] is True, part
    assert kernel["non_manifold_edges"] == 0, part
    assert kernel["boundary_edges"] == 0, part
    assert kernel["degenerate_faces"] == 0, part
    assert kernel["faces"] > 12, f"{part} is a stub, not hardware"
    # ``units("mm")`` in the source: the kernel reports millimetres, and the
    # exported GLB is in metres (checked on import in the integration test).
    assert all(1.0 <= value <= 400.0 for value in kernel["size_mm"]), kernel["size_mm"]


@_needs_cli()
def test_a_part_is_cached_until_it_is_forced(tmp_path):
    first = sculta.build_part("pouch_molle", str(tmp_path), force=True)
    again = sculta.build_part("pouch_molle", str(tmp_path))
    rebuilt = sculta.build_part("pouch_molle", str(tmp_path), force=True)

    assert again.observation.get("cached") is True
    assert rebuilt.observation.get("cached") is not True
    assert first.glb == again.glb == rebuilt.glb


@_needs_cli()
def test_a_broken_part_is_a_loud_failure_not_a_fallback_box(tmp_path):
    parts = tmp_path / "parts"
    parts.mkdir()
    (parts / "broken.sculta").write_text('units("mm")\nbox(10, 10, 10) | shell(400)\n')

    with pytest.raises(sculta.ScultaError, match="failed"):
        sculta.build_part("broken", str(tmp_path / "out"), {"hardware_source_dir": str(parts)})

    # Nothing half-written is left behind for the next run to import.
    out = tmp_path / "out"
    assert not [name for name in os.listdir(out) if name.endswith(".glb")]


def test_bridge_reports_how_to_install_the_cli_when_it_is_missing(monkeypatch):
    monkeypatch.setattr(sculta, "_cli_script", lambda: "")
    info = sculta.cli_info()
    assert info["available"] is False
    assert info["install_hint"] == f"npm install {sculta.NPM_PACKAGE}"
    with pytest.raises(sculta.ScultaError, match="npm install"):
        sculta.build_part("pouch_molle", "/tmp/never-written", {})


# --------------------------------------------------------------------------- #
# end to end: the detail reaches the export as the part, seated on the body
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def hardware_build():
    if not shutil.which("node") or not sculta.cli_info()["available"]:
        pytest.skip("sculta CLI unavailable")
    try:
        import importlib

        importlib.import_module("bpy")
    except Exception as exc:  # bpy cannot load its shared libraries here
        pytest.skip(f"bpy runtime unavailable: {exc}")
    from bpy_scripts.pipeline import run_full_pipeline

    result = run_full_pipeline("", region="MULTI", params={"variant": "male", "outfit": LOADOUT})
    return result


def _stage(result, name):
    return next(stage for stage in result["stages"] if stage["stage"] == name)


@pytest.mark.integration
def test_the_loadout_exports_with_hardware_parts(hardware_build):
    assert hardware_build["status"] == "pass", json.dumps(hardware_build, indent=2)[-4000:]

    shell = _stage(hardware_build, "shell")["metrics"]
    assert shell["hardware"]["bridge"]["available"] is True
    assert shell["hardware"]["built"] == len(HARDWARE_DETAILS)
    assert shell["hardware"]["boxes"] == shell["detail_count"] - len(HARDWARE_DETAILS)

    by_id = {detail["id"]: detail for detail in shell["details"]}
    for detail_id, part in HARDWARE_DETAILS.items():
        detail = by_id[detail_id]
        assert detail["source"] == "hardware", detail_id
        assert detail["hardware"]["part"] == part, detail_id
        assert detail["hardware"]["kernel"]["watertight"] is True, detail_id
        # The part is geometry, not a box: the beveled box was 56 verts / 54 faces.
        assert detail["stats"]["vertex_count"] > 56, detail_id
        assert detail["stats"]["face_count"] > 54, detail_id


@pytest.mark.integration
def test_hardware_parts_are_seated_on_the_body_not_floating(hardware_build):
    """The back of each part sits at ``gap`` from the body surface."""
    import bpy

    shell = _stage(hardware_build, "shell")["metrics"]
    settings = config.load_outfit(LOADOUT)
    gaps = {
        detail["id"]: detail["gap"]
        for detail in config.outfit_details(settings, config.outfit_pieces(settings))
    }

    from mathutils import Vector

    tilts = {
        detail["id"]: detail["tilt_deg"]
        for detail in config.outfit_details(settings, config.outfit_pieces(settings))
    }

    # The shrinkwrap stage joins every detail into CLOTH_Shell; the shell
    # checkpoint is the last file where a detail is still its own object.
    checkpoint = _stage(hardware_build, "shell")["checkpoint"]
    bpy.ops.wm.open_mainfile(filepath=checkpoint)

    for detail in shell["details"]:
        if detail["source"] != "hardware":
            continue
        obj = bpy.data.objects.get(detail["object"])
        assert obj is not None, detail["id"]
        # The seating was recorded by the shell stage from real vertex extents,
        # not from the `size` in outfits.json.
        assert obj["sculta_seat_gap_m"] == pytest.approx(gaps[detail["id"]], abs=1e-6)
        back = obj["sculta_back_m"]
        centre = Vector(detail["position"])
        outward = (obj.matrix_world.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
        distances = [
            (obj.matrix_world @ vertex.co - centre).dot(outward) for vertex in obj.data.vertices
        ]
        # The mounting face is the rearmost point of the part. A tilted detail
        # (the holster) is rotated after seating, so its extent along the normal
        # is not the authored depth — allow that slack, but no more.
        if tilts[detail["id"]]:
            assert abs(min(distances) - back) <= 0.02, detail["id"]
        else:
            assert min(distances) == pytest.approx(back, abs=1e-5), detail["id"]
        # And the part has real depth in front of that face (a flat plate fails).
        assert max(distances) - min(distances) > 0.01, detail["id"]


@pytest.mark.integration
def test_export_glb_carries_the_hardware_geometry(hardware_build):
    shell = _stage(hardware_build, "shell")["metrics"]
    export = _stage(hardware_build, "export")["metrics"]

    hardware_faces = sum(
        detail["stats"]["face_count"]
        for detail in shell["details"]
        if detail["source"] == "hardware"
    )
    box_faces = sum(
        detail["stats"]["face_count"] for detail in shell["details"] if detail["source"] == "box"
    )
    assert hardware_faces > box_faces * 3
    assert export["glb_validation"]["ok"] is True
    assert export["exports"]["glb"]["path"].endswith(".glb")
    assert export["exports"]["glb"]["bytes"] >= 4096


def test_parts_output_is_a_build_product():
    """Built GLBs land under outputs/, which stays out of version control."""
    assert os.path.basename(os.path.join(OUTPUTS_ROOT, "_hardware")) == "_hardware"
    # pytest redirects OUTPUTS_ROOT to a temp dir, so check the repo path itself.
    repo_outputs = os.path.join(REPO_ROOT, "outputs")
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", os.path.join(repo_outputs, "_hardware", "pouch_molle.glb")],
        cwd=REPO_ROOT,
        check=False,
    )
    assert ignored.returncode == 0, "outputs/ must stay out of git"
    # ... and the authored sources that *are* committed are not ignored.
    tracked = subprocess.run(
        ["git", "check-ignore", "-q", os.path.join(sculta.parts_dir(), "pouch_molle.sculta")],
        cwd=REPO_ROOT,
        check=False,
    )
    assert tracked.returncode == 1, "assets/hardware/*.sculta must be tracked"
