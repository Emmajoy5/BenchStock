"""Self-storage export for the microbial catalog.

Dumps the SQLite catalog to plain, portable files that you own and store
anywhere (local drive, USB, git, archive) -- no SharePoint, no Power BI, no
network. Three views are produced:

    export/
      *.csv            one CSV per table (relational, open in any spreadsheet)
      catalog.json     nested, per-organism JSON (for scripts / R / pandas)
      catalog_flat.csv denormalized one-row-per-organism sheet (quick browsing)

Usage:
    python export_catalog.py [out_dir]     # defaults to ./export
"""
import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = "microbe_catalog.db"
TABLES = ["organisms", "accessions", "plate_images", "models",
          "brewing_relevance", "tags", "revival_log", "gram_stain_images",
          "feedback", "labs"]


def export_csvs(conn: sqlite3.Connection, out: Path):
    cur = conn.cursor()
    for table in TABLES:
        cur.execute(f"SELECT * FROM {table}")
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        with (out / f"{table}.csv").open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows(rows)
    return len(TABLES)


def export_json(conn: sqlite3.Connection, out: Path):
    cur = conn.cursor()
    orgs = cur.execute("SELECT * FROM organisms ORDER BY collection_id").fetchall()
    org_cols = [d[0] for d in cur.description]
    payload = {"schema_version": "v1",
               "exported_at": datetime.now(timezone.utc).isoformat(),
               "organisms": []}
    for org in orgs:
        oid = org[0]
        rec = dict(zip(org_cols, org))
        for table, key in [("accessions", "accessions"), ("plate_images", "plate_images"),
                           ("models", "models"), ("tags", "tags"), ("revival_log", "revival_log"),
                           ("gram_stain_images", "gram_stain_images")]:
            cur.execute(f"SELECT * FROM {table} WHERE organism_id=?", (oid,))
            cols = [d[0] for d in cur.description]
            rec[key] = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur.execute("SELECT * FROM brewing_relevance WHERE organism_id=?", (oid,))
        rel = cur.fetchone()
        if rel:
            rel_cols = [d[0] for d in cur.description]
            rec["brewing_relevance"] = dict(zip(rel_cols, rel))
        payload["organisms"].append(rec)
    (out / "catalog.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return len(payload["organisms"])


def export_flat_csv(conn: sqlite3.Connection, out: Path):
    cur = conn.cursor()
    sql = """
      SELECT o.collection_id, o.full_name, o.genus, o.species, o.strain, o.collection_type,
             o.ncbi_taxonomy_id, o.target_status, o.notes, o.added_by, o.gram_stain,
             o.viability_category, o.revival_interval_days, o.last_revival_date,
             GROUP_CONCAT(DISTINCT a.culture_collection || ' ' || a.accession_number) AS accessions,
             GROUP_CONCAT(DISTINCT t.tag) AS tags,
             b.role, b.attenuation_min, b.attenuation_max, b.temp_range_c,
             b.flavor_compounds, b.off_flavor_potential, b.spoilage_risk, b.application_notes,
             COUNT(DISTINCT m.model_id) AS model_count,
             SUM(CASE WHEN m.is_print_ready = 1 THEN 1 ELSE 0 END) AS print_ready_count,
             COUNT(DISTINCT i.image_id) AS image_count
      FROM organisms o
      LEFT JOIN accessions a        ON a.organism_id = o.organism_id
      LEFT JOIN tags t              ON t.organism_id = o.organism_id
      LEFT JOIN brewing_relevance b ON b.organism_id = o.organism_id
      LEFT JOIN models m            ON m.organism_id = o.organism_id
      LEFT JOIN plate_images i      ON i.organism_id = o.organism_id
      GROUP BY o.organism_id ORDER BY o.collection_id
    """
    rows = cur.execute(sql).fetchall()
    cols = [d[0] for d in cur.description]
    with (out / "catalog_flat.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return len(rows)


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("export")
    out.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    n_csv = export_csvs(conn, out)
    n_json = export_json(conn, out)
    n_flat = export_flat_csv(conn, out)
    conn.close()
    print(f"Exported {n_csv} tables -> CSVs, {n_json} organisms -> JSON, "
          f"{n_flat} rows -> flat CSV, into {out}/")


if __name__ == "__main__":
    main()
