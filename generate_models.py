"""Generate procedural 3D models for each catalog species and register them.

Standalone CLI companion to app.py's "Generate 3D model" button -- useful for
regenerating every species's stylized models in one batch (e.g. after editing
shape_config.py). Uses the same fallback chain as the live app, so every
species gets a model, not just ones with a hand-picked shape config.

For every organism in the catalog, generates two watertight meshes:
  - a `cell` model (microscopic morphology, stylistically enlarged)
  - a `colony` model (plate/colony morphology)

Each is exported as binary STL (print-ready) + GLB (web preview), registered in
the `models` table, then the dashboard and self-storage export are regenerated.

Usage:  python generate_models.py
"""
import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

import microbe3d as m3
import scene3d
from shape_config import resolve_shape_config
from build_catalog import load_catalog, DASHBOARD_TEMPLATE
from export_catalog import export_csvs, export_flat_csv, export_json

DB_PATH = "microbe_catalog.db"
MODELS_DIR = Path("models")


def build_mesh(kind, params):
    if kind == "ellipsoid":
        return m3.ellipsoid(params["rx"], params["ry"], params["rz"])
    if kind == "rod":
        return m3.capsule(params["radius"], params["length"])
    if kind == "coccus":
        return m3.sphere(params["radius"])
    raise ValueError(f"unknown kind: {kind}")


def _stable_seed(text):
    """Deterministic seed from a collection ID -- see app.py's _stable_seed
    for why this isn't just hash(text)."""
    return int(hashlib.md5(text.encode("utf-8")).hexdigest()[:8], 16)


def build_colony_mesh_and_texture(cid, params, seed):
    """Same textured colony-cluster pipeline as app.py's generate_models_for
    -- a synthetic plate scene fed into photo_colony_plate(), so this CLI's
    batch output matches what the live app produces."""
    height, tex_img = m3.colony_cluster_scene(
        color=tuple(params.get("color", (0.87, 0.84, 0.76))),
        n_colonies=params.get("n_colonies", 14),
        colony_radius_mm=tuple(params.get("colony_radius_mm", (5.0, 13.0))),
        profile=params.get("profile", "raised"),
        texture_style=params.get("texture_style", "granular"),
        edge=params.get("edge", "entire"),
        seed=seed,
    )
    mesh = m3.photo_colony_plate(height)
    return mesh, None


def filename(cid, mtype, fmt, version=1):
    return f"{cid}-{mtype}-{fmt}-v{version}"


def regenerate_dashboard(conn):
    data = load_catalog(conn)
    html = DASHBOARD_TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    Path("dashboard.html").write_text(html, encoding="utf-8")


def regenerate_export(conn):
    out = Path("export")
    out.mkdir(exist_ok=True)
    export_csvs(conn, out)
    export_json(conn, out)
    export_flat_csv(conn, out)


def main():
    MODELS_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # clear any previously generated procedural models for a clean, idempotent run
    cur.execute("DELETE FROM models WHERE source='procedural'")

    orgs = cur.execute("SELECT * FROM organisms ORDER BY collection_id").fetchall()

    today = date.today().isoformat()
    generated = []
    for org in orgs:
        cid = org["collection_id"]
        cfg = resolve_shape_config(org)
        seed = _stable_seed(cid)
        for mtype, shape in [("colony", cfg["colony"]), ("cell", cfg["cell"])]:
            base = filename(cid, mtype, "STL")
            stl_path = MODELS_DIR / f"{base}.stl"
            glb_path = MODELS_DIR / f"{base}.glb"
            if mtype == "colony":
                mesh, tex_path = build_colony_mesh_and_texture(cid, shape, seed)
                m3.write_stl_binary(mesh, stl_path)
                scene3d.write_colony_scene(glb_path, shape, seed)
            else:
                mesh = build_mesh(shape["kind"], shape)
                m3.write_stl_binary(mesh, stl_path)
                scene3d.write_cell_scene(glb_path, mesh, tuple(shape.get("color", (0.92, 0.90, 0.85))))
            cur.execute(
                """INSERT INTO models
                   (organism_id, model_type, source, file_format, file_path,
                    scale_factor, level_of_detail, is_print_ready, is_watertight,
                    fidelity_score, qa_status, version, created_date, notes)
                   VALUES (?, ?, 'procedural', 'STL', ?, 1.0, 'low', 1, 1, NULL,
                           'review', 1, ?, ?)""",
                (org["organism_id"], mtype, str(stl_path), today,
                 f"Procedural {mtype} model; GLB companion: {glb_path.name}"),
            )
            generated.append((cid, mtype, mesh.vertices.shape[0], mesh.faces.shape[0]))

    conn.commit()
    regenerate_dashboard(conn)
    regenerate_export(conn)
    conn.close()

    print(f"Generated {len(generated)} models:\n")
    for cid, mtype, nv, nf in generated:
        print(f"  {cid:16s} {mtype:8s} {nv:5d} verts  {nf:5d} faces")


if __name__ == "__main__":
    main()
