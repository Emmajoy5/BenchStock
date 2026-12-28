"""Bulk edit: change many records at once from the catalogue.

Tick records on the catalogue page, choose what to change, see a preview of
every record that will change (and any that can't, with the reason), then
apply. Each record gets its own history entry. What can be changed: the
project, the storage box, the data category, the check schedule, and tags.
The same rules as editing one record apply: you need edit rights on each
record, and only a project's owner (or a lab administrator) can move records
out of a project.
"""
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

bp = Blueprint("bulk", __name__)
core = None
MAX = 500
ACTIONS = {"project": "Move to another project", "box": "Move to another box", "category": "Set the data category",
           "schedule": "Set the check schedule", "tag_add": "Add a tag", "tag_remove": "Remove a tag"}


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)


def _selected():
    cids = [c.strip().upper() for c in request.values.getlist("cid") if c.strip()]
    return list(dict.fromkeys(cids))[:MAX]


def _plan(conn, cids, action, f):
    """[(data, problem or None, description)] for each selected record."""
    import storage
    out = []
    tid = core.tenant_id()
    target_project = None
    if action == "project":
        target_project = core._chosen_project(conn, f.get("project_id", ""))
    box = None
    if action == "box" and storage.defined(conn, tid):
        raw = f.get("storage_box_id", "")
        box = conn.execute("SELECT b.*, fz.name AS freezer FROM storage_boxes b JOIN storage_freezers fz ON "
                           "fz.freezer_id=b.freezer_id WHERE b.box_id=? AND b.tenant_id=? AND b.active=1",
                           (int(raw) if raw.isdigit() else -1, tid)).fetchone()
    for cid in cids:
        data = core.get_organism(cid)
        if data is None:
            continue
        org = data["org"]
        problem, what = None, ""
        if not data["can_edit"]:
            problem = "you can't change this record"
        elif action == "project":
            if target_project is None:
                problem = "choose a project you can add records to"
            elif core.project_role(conn, org["project_id"]) != "owner":
                problem = "only the project's owner can move it out of its project"
            elif target_project == org["project_id"]:
                problem = "already in that project"
            else:
                what = "project changes"
        elif action == "box":
            if storage.defined(conn, tid):
                if box is None:
                    problem = "choose a box"
                else:
                    what = f"to {storage.box_label(box)}, position kept"
                    if org["storage_position"]:
                        _, bad = storage.normalise_position(org["storage_position"], box["rows"], box["cols"])
                        if bad:
                            problem = f"its position {org['storage_position']} is not in that box"
            else:
                if not (f.get("storage_freezer") or "").strip() or not (f.get("storage_box") or "").strip():
                    problem = "give the freezer and box"
                else:
                    what = "to " + " / ".join(x for x in (f.get("storage_freezer"), f.get("storage_rack"),
                                                          f.get("storage_box")) if x and x.strip()) + ", position kept"
        elif action == "category":
            if f.get("data_category") not in core.DATA_CATEGORY_LABELS:
                problem = "choose a data category"
            else:
                what = f"data category: {core.DATA_CATEGORY_LABELS[f.get('data_category')]}"
        elif action == "schedule":
            days = (f.get("days") or "").strip()
            if days and (not days.isdigit() or not 1 <= int(days) <= 3650):
                problem = "the interval must be 1 to 3650 days"
            elif days and not data["rtype"].get("schedule") and not data["rtype"].get("microbe_tools"):
                problem = "this kind of record has no check schedule"
            else:
                what = f"checked every {days} days" if days else "no check schedule"
        elif action in ("tag_add", "tag_remove"):
            tag = re.sub(r"\s+", " ", (f.get("tag") or "")).strip()[:60]
            if not tag:
                problem = "give the tag"
            else:
                what = ("add tag " if action == "tag_add" else "remove tag ") + tag
        else:
            abort(400)
        out.append((data, problem, what))
    return out, target_project, box


@bp.route("/bulk", methods=["GET", "POST"])
def bulk_edit():
    import audit
    import storage
    cids = _selected()
    if not cids:
        flash("Tick at least one record in the catalogue first.")
        return redirect(url_for("catalog"))
    f = request.form if request.method == "POST" else request.args
    action = f.get("action", "")
    conn = core.db()
    projects = core.editable_projects(conn)
    plan, target_project, box = _plan(conn, cids, action, f) if action in ACTIONS else ([], None, None)
    if request.method == "POST" and f.get("confirm") == "1" and action in ACTIONS:
        n = 0
        note = f"Bulk edit of {len([p for p in plan if p[1] is None])} record(s): {ACTIONS[action].lower()}."
        for data, problem, what in plan:
            if problem:
                continue
            oid = data["org"]["organism_id"]
            with audit.track(conn, oid, "bulk", note):
                if action == "project":
                    conn.execute("UPDATE organisms SET project_id=?, updated_at=datetime('now') WHERE organism_id=?",
                                 (target_project, oid))
                elif action == "box":
                    if box is not None:
                        loc = (box["freezer"], box["rack"] or None, box["name"])
                    else:
                        loc = tuple((f.get(k) or "").strip()[:80] or None for k in
                                    ("storage_freezer", "storage_rack", "storage_box"))
                    conn.execute("UPDATE organisms SET storage_freezer=?, storage_rack=?, storage_box=?, "
                                 "updated_at=datetime('now') WHERE organism_id=?", (*loc, oid))
                elif action == "category":
                    conn.execute("UPDATE organisms SET data_category=?, updated_at=datetime('now') WHERE organism_id=?",
                                 (f.get("data_category"), oid))
                elif action == "schedule":
                    days = (f.get("days") or "").strip()
                    conn.execute("UPDATE organisms SET viability_category=?, revival_interval_days=?, "
                                 "updated_at=datetime('now') WHERE organism_id=?",
                                 ("periodic" if days else "unknown", int(days) if days else None, oid))
                elif action == "tag_add":
                    tag = re.sub(r"\s+", " ", f.get("tag")).strip()[:60]
                    if not conn.execute("SELECT 1 FROM tags WHERE organism_id=? AND tag=?", (oid, tag)).fetchone():
                        conn.execute("INSERT INTO tags (organism_id, tenant_id, tag) VALUES (?,?,?)",
                                     (oid, data["org"]["tenant_id"], tag))
                elif action == "tag_remove":
                    tag = re.sub(r"\s+", " ", f.get("tag")).strip()[:60]
                    conn.execute("DELETE FROM tags WHERE organism_id=? AND tag=?", (oid, tag))
            n += 1
        conn.commit()
        conn.close()
        skipped = len(plan) - n
        flash(f"Changed {n} record(s)." + (f" {skipped} could not be changed; see the preview for why." if skipped else "")
              + " Each change is in the record's history.")
        return redirect(url_for("catalog"))
    st_defined = storage.defined(conn, core.tenant_id())
    conn.close()
    return render_template("bulk.html", cids=cids, action=action, actions=ACTIONS, plan=plan, f=f, projects=projects,
                           storage_defined=st_defined, categories=core.DATA_CATEGORY_LABELS,
                           ready=bool(plan) and any(p[1] is None for p in plan))
