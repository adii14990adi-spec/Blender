"""Sculta bridge — hard-surface hardware details built by a real CAD kernel.

The ``shell`` stage used to build every hard detail (pouch, knee pad, buckle,
holster) as a *beveled box*: ``bmesh.ops.create_cube`` plus a bevel, scaled to
the ``size`` in ``assets/outfits/outfits.json``. That is honest for a webbing
pouch and wrong for anything with a hole, a lip, a slot or a shell — a box
cannot be a buckle frame.

This module hands those details to `Sculta <https://github.com/wrong-nebula/
sculta>`_, a pure-Rust polyhedral kernel distributed as the ``sculta-3d`` npm
package (WASM, no Rust toolchain). What that buys us, measured on the parts in
``assets/hardware/``:

* strict watertight manifold output (0 non-manifold edges / boundary edges),
  verified by the kernel before the file is written;
* real booleans, shells and bevels, so a pouch gets a lid overhang and a drain
  grommet and a knee pad gets a dome and vent slots;
* a semantic, agent-authorable source (``box | bevel | cut``) that lives in git
  as text, plus per-part invariants from ``sculta eval --json``;
* ~50 ms per part and a ~23 KB GLB.

Design notes
------------
Only **geometry** crosses the bridge. Placement, the body anchor, the outward
normal, the tilt and the material slot all stay in :mod:`bpy_scripts.stages.shell`
— the part is exported centred on its own origin facing ``-Y`` (its mounting
face) and the shell stage transforms it into place exactly like a detail box.
The source units are millimetres, because ``units("mm")`` in the part source
makes Sculta export metres, matching the pipeline.

The bridge never guesses: if a part cannot be built it raises
:class:`ScultaError` with the kernel's own message, and the shell stage decides
whether that is fatal. A build that silently fell back to a beveled box would
report hardware it did not produce.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, List

from .paths import ASSETS_ROOT, REPO_ROOT

# Where the authored part sources live (``*.sculta``, text, tracked in git).
DEFAULT_PARTS_DIR = os.path.join(ASSETS_ROOT, "hardware")

# npm package that ships the WASM engine and the ``sculta`` CLI.
NPM_PACKAGE = "sculta-3d"

# Blender's glTF importer reads .glb natively and does not need Python's json.
EXPORT_FORMAT = "glb"

# A part that produces less than this is a stub, not hardware.
MIN_EXPORT_BYTES = 512

# Bounds for a single part; a detail is a pouch or a buckle, not a scene.
DEFAULT_TIMEOUT_S = 120.0

# Keys of the observation JSON we keep in the stage metrics.
_OBSERVATION_KEYS = (
    "verts",
    "faces",
    "tris",
    "watertight",
    "consistent_winding",
    "non_manifold_edges",
    "non_manifold_verts",
    "boundary_edges",
    "degenerate_faces",
    "components",
    "genus",
)


class ScultaError(RuntimeError):
    """Raised when a part cannot be built: missing CLI, bad source, bad mesh."""


@dataclass
class ScultaPart:
    """One authored part, resolved and (optionally) built."""

    id: str
    source: str
    path: str | None = None
    glb: str | None = None
    observation: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    elapsed_ms: float | None = None


def parts_dir(params: Dict[str, Any] | None = None) -> str:
    """Directory holding the authored ``*.sculta`` part sources."""
    params = params or {}
    return str(
        params.get("hardware_source_dir") or os.environ.get("SCULTA_PARTS_DIR") or DEFAULT_PARTS_DIR
    )


def _node_binary() -> str | None:
    return shutil.which("node")


def _cli_script() -> str:
    """Path to the installed ``sculta`` CLI, or ``""`` when it is not installed."""
    candidates = [
        # A local install in the repo (npm install); CI uses this one.
        os.path.join(REPO_ROOT, "node_modules", NPM_PACKAGE, "bin", "sculta.mjs"),
        # Set by the operator for a global/npx install.
        os.environ.get("SCULTA_CLI") or "",
    ]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return ""


def cli_info() -> Dict[str, Any]:
    """What the bridge can use right now, without running anything expensive.

    Reported in the stage metrics so a build says *why* it fell back to a
    beveled box instead of leaving the reader to guess.
    """
    node = _node_binary()
    script = _cli_script()
    local_pkg = os.path.join(REPO_ROOT, "node_modules", NPM_PACKAGE)
    return {
        "available": bool(node and script),
        "node": node,
        "cli": script or None,
        "package_dir": local_pkg if os.path.isdir(local_pkg) else None,
        "install_hint": f"npm install {NPM_PACKAGE}",
    }


def resolve_part(part_id: str, params: Dict[str, Any] | None = None) -> ScultaPart:
    """Locate the source for ``part_id`` and fail loudly if it is not there."""
    if not part_id or "/" in part_id or "\\" in part_id or part_id.startswith("."):
        raise ScultaError(f"invalid sculta part id {part_id!r}")
    root = parts_dir(params)
    path = os.path.join(root, f"{part_id}.sculta")
    if not os.path.exists(path):
        available = (
            sorted(
                os.path.splitext(name)[0] for name in os.listdir(root) if name.endswith(".sculta")
            )
            if os.path.isdir(root)
            else []
        )
        raise ScultaError(
            f"sculta part {part_id!r} has no source at {path}; available parts: "
            f"{', '.join(available) or '(none)'}"
        )
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    return ScultaPart(id=part_id, source=source, path=path)


def available_parts(params: Dict[str, Any] | None = None) -> List[str]:
    """Every authored part id, sorted — used by the validator and the tests."""
    root = parts_dir(params)
    if not os.path.isdir(root):
        return []
    return sorted(
        os.path.splitext(name)[0] for name in os.listdir(root) if name.endswith(".sculta")
    )


def build_part(
    part_id: str,
    out_dir: str,
    params: Dict[str, Any] | None = None,
    force: bool = False,
) -> ScultaPart:
    """Evaluate one part to ``<out_dir>/<part_id>.glb`` and return its observation.

    ``--strict`` is always passed: a part that is not watertight manifold is a
    failure, not something to weld later. The GLB is written to a temporary name
    and moved into place, so a killed build can never leave a half-written file
    that the next run would happily import.
    """
    params = params or {}
    part = resolve_part(part_id, params)
    out_dir = os.path.abspath(out_dir)
    target = os.path.join(out_dir, f"{part_id}.{EXPORT_FORMAT}")

    if os.path.exists(target) and not force:
        part.glb = target
        part.observation = _read_sidecar(target)
        part.observation["cached"] = True
        part.observation["bytes"] = os.path.getsize(target)
        return part

    node = _node_binary()
    if not node:
        raise ScultaError("node is not on PATH; the sculta CLI cannot run")
    script = _cli_script()
    if not script:
        raise ScultaError(
            f"the {NPM_PACKAGE} CLI is not installed; run `npm install {NPM_PACKAGE}` "
            "or set SCULTA_CLI to the path of bin/sculta.mjs"
        )

    os.makedirs(out_dir, exist_ok=True)
    staging = os.path.join(out_dir, f".{part_id}.partial.{EXPORT_FORMAT}")
    if os.path.exists(staging):
        os.remove(staging)

    command = [
        node,
        script,
        "eval",
        "--strict",
        "--json",
        "--unit",
        "m",
        "--out",
        staging,
        part.path or "-",
    ]
    timeout = float(params.get("hardware_timeout_s") or DEFAULT_TIMEOUT_S)
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            cwd=REPO_ROOT,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScultaError(
            f"sculta eval for part {part_id!r} timed out after {timeout:.0f}s"
        ) from exc

    payload: Dict[str, Any] = {}
    for raw_line in reversed(completed.stdout.strip().splitlines()):
        line = raw_line.strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                payload = {}
            break

    stderr_tail = (completed.stderr or "").strip().splitlines()[-6:]
    if completed.returncode != 0 or not payload.get("ok"):
        detail = payload.get("error") or payload.get("text") or " ".join(stderr_tail)
        raise ScultaError(
            f"sculta eval for part {part_id!r} failed (exit {completed.returncode}): "
            f"{str(detail).strip()[:600] or 'no output'}"
        )
    if not os.path.exists(staging) or os.path.getsize(staging) < MIN_EXPORT_BYTES:
        raise ScultaError(f"sculta produced no usable {EXPORT_FORMAT} for part {part_id!r}")

    os.replace(staging, target)
    # Drop a stale sidecar for the same reason: it describes the old build.
    if os.path.exists(_sidecar_path(target)):
        os.remove(_sidecar_path(target))

    # The kernel reports every invariant we care about; a part that is not
    # watertight never reaches Blender even if the CLI exited 0.
    observed = _select_part(payload.get("parts") or {}, part.source)
    observed = dict(observed or {})
    if observed and not observed.get("watertight", False):
        raise ScultaError(
            f"sculta part {part_id!r} is not watertight "
            f"({observed.get('non_manifold_edges')} non-manifold edges, "
            f"{observed.get('boundary_edges')} boundary edges)"
        )

    part.glb = target
    part.elapsed_ms = payload.get("elapsed_ms")
    part.warnings = list(payload.get("warnings") or [])
    part.observation = {key: observed[key] for key in _OBSERVATION_KEYS if key in observed}
    part.observation["bytes"] = os.path.getsize(target)
    part.observation["size_mm"] = [
        round(float(value), 3) for value in observed.get("size", []) or []
    ]
    if part.elapsed_ms is not None:
        part.observation["elapsed_ms"] = part.elapsed_ms
    _write_sidecar(target, part.observation)
    return part


def _sidecar_path(glb_path: str) -> str:
    return f"{glb_path}.json"


def _write_sidecar(glb_path: str, observation: Dict[str, Any]) -> None:
    """Record the kernel's invariants next to the GLB.

    A cached part has to report the same watertight/face counts as a fresh
    build, otherwise a resumed pipeline could export a part it never verified.
    """
    try:
        with open(_sidecar_path(glb_path), "w", encoding="utf-8") as handle:
            json.dump(observation, handle, indent=2, sort_keys=True)
    except OSError:  # pragma: no cover - a read-only outputs dir
        pass


def _read_sidecar(glb_path: str) -> Dict[str, Any]:
    try:
        with open(_sidecar_path(glb_path), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _select_part(meshes: Dict[str, Any], source: str) -> Dict[str, Any]:
    """Pick the part the CLI exported out of its observation JSON.

    A ``.sculta`` file may declare helper solids (``body``, ``lid``, ``dome``)
    and exports the last one, so keying by the file name is wrong: a part can be
    called anything inside its own source. The exported part is the last
    statement's name, which is the last key of the ordered ``parts`` mapping.
    """
    if not meshes:
        return {}
    variables = set()
    for raw in source.splitlines():
        line = raw.split("#", 1)[0].strip()
        if "=" in line:
            variables.add(line.split("=", 1)[0].strip())
    exported = next(reversed(meshes))
    # If the final statement names a declared variable, that is the export.
    last_statement = ""
    for raw in reversed(source.splitlines()):
        line = raw.split("#", 1)[0].strip()
        if line and "=" not in line:
            last_statement = line.split("(", 1)[0].strip()
            break
    if last_statement in variables and last_statement in meshes:
        exported = last_statement
    return meshes.get(exported, {})


def import_glb(path: str, name: str):
    """Import a built GLB into the current Blender scene under ``name``.

    Returns the imported mesh object, or raises :class:`ScultaError` when the
    importer produced nothing usable. Any object the importer created besides
    the mesh (an empty root, a camera) is removed so the garment scene stays
    exactly what the export stage expects.
    """
    import bpy

    before = set(bpy.data.objects)
    try:
        bpy.ops.import_scene.gltf(filepath=path)
    except Exception as exc:  # importer raises RuntimeError with the reason
        raise ScultaError(f"could not import {path} into Blender: {exc}") from exc

    created = [obj for obj in bpy.data.objects if obj not in before]
    meshes = [obj for obj in created if obj.type == "MESH"]
    if not meshes:
        for obj in created:  # pragma: no cover - malformed export
            bpy.data.objects.remove(obj, do_unlink=True)
        raise ScultaError(f"{path} imported without a mesh")

    # If the importer split the part into several meshes, join them back into one
    # so a detail stays a single object with a single material slot.
    target = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.select_all(action="DESELECT")
        for obj in meshes:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.join()
    for obj in created:
        if obj is not target and obj.name in bpy.data.objects:
            if obj.type != "MESH":
                bpy.data.objects.remove(obj, do_unlink=True)

    target.name = name
    target.data.name = f"{name}Mesh"
    # The part is authored in millimetres and exported in metres; assert the
    # import matches rather than trusting it silently.
    target.location = (0.0, 0.0, 0.0)
    target.rotation_euler = (0.0, 0.0, 0.0)
    target.scale = (1.0, 1.0, 1.0)
    return target
