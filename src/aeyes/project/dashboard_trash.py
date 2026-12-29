"""Reversible dashboard removal of work while retaining project provenance."""

from .database import read_snapshot
from .navigation import list_project, native_activity
from .operations import OperationConflictError
from .source import _write_scope


def _entries(db, project_id):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='dashboard_trash'").fetchone():
        return []
    return [dict(row) for row in db.execute("""
        SELECT kind,item_id,label FROM dashboard_trash WHERE project_id=? ORDER BY kind,item_id
    """, (project_id,))]


def _items(data):
    for scene in data["directed_scenes"]:
        title = _scene_label(scene["scene"], scene.get("display_name")) if scene.get("scene") else scene.get("display_name") or scene["target"]
        yield "scene", scene["scene_id"], title
        for run in scene["runs"]:
            yield "dsa", run["model_run_id"], f"{title} · {run['model_name']}"
    for draft in data["scene_preparations"]:
        yield "preparation", draft["preparation_id"], _scene_label(draft["specification"]["scene"], draft.get("display_name"))
    for scan in data["native_pass1"]:
        yield "pass1", scan["scan_id"], f"{scan['model']} · {scan['start_seconds']}–{scan['end_seconds']} sec"
    for scan in data["pass1_scans"]:
        yield "pass1", scan["run_key"], scan["legacy_run_id"]
    for run in data["native_pass2"]:
        yield "pass2", run["run_id"], f"Pass 2 · {run['completed_blocks']}/{run['total_blocks']} blocks"
    for revision in _native_revisions(data):
        yield "editorial", revision["block_builder_revision_id"], _revision_label(revision)


def _native_revisions(data):
    native_scenes = {row["scene_id"] for row in data["directed_scenes"] if row.get("mode") == "native"}
    return [row for row in data["block_builder_revisions"]
            if row.get("workflow") == "pass1" or row.get("review_scope_id") in native_scenes]


def _revision_label(revision):
    return f"Block Builder revision {revision.get('legacy_revision', revision['revision_number'])}"


def _blockers(data, trash):
    revisions = _native_revisions(data)
    tagged = {(row["kind"], row["item_id"]) for row in trash}
    labels = {(kind, identity): label for kind, identity, label in _items(data)}
    scenes = {(kind, identity): scene for scene in data["directed_scenes"] for kind, identity in (
        ("scene", scene["scene_id"]), ("preparation", scene.get("preparation_id")),
    )}
    result = {}
    for item in trash:
        kind, identity = item["kind"], item["item_id"]
        field = {"pass1": "scan_id", "dsa": "model_run_id"}.get(kind)
        scene = scenes.get((kind, identity))
        if scene:
            dependencies = [
                ("dsa", run["model_run_id"], labels["dsa", run["model_run_id"]]) for run in scene["runs"]
            ]
        elif field:
            dependencies = [("editorial", row["block_builder_revision_id"], _revision_label(row))
                            for row in revisions if row.get(field) == identity]
        elif kind == "editorial":
            dependencies = [("pass2", row["run_id"], f"Pass 2 · {row['status']}")
                            for row in data["native_pass2"] if row["revision_id"] == identity]
        else:
            continue
        result[identity] = [
            {"kind": kind, "item_id": child, "label": label, "trashed": (kind, child) in tagged}
            for kind, child, label in dependencies
        ]
    return result


def _purge_details(db, data, trash):
    scene_ids = {scene["scene_id"]: scene["scene_id"] for scene in data["directed_scenes"]}
    scene_ids.update({scene["preparation_id"]: scene["scene_id"] for scene in data["directed_scenes"]
                      if scene.get("preparation_id")})
    result_ids = {run["run_id"]: run["result_id"] for run in data["native_pass2"] if run.get("result_id")}
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    details = {}
    for item in trash:
        kind, identity = item["kind"], item["item_id"]
        if kind in {"scene", "preparation"} and identity in scene_ids:
            count = db.execute("SELECT count(*) FROM human_assessment WHERE review_scope_id=?",
                               (scene_ids[identity],)).fetchone()[0]
            if count:
                details[identity] = {"review_count": count}
        if kind == "pass2" and identity in result_ids:
            result = result_ids[identity]
            exports = [row["path"] for row in data["exports"] if row.get("result_id") == result]
            details[identity] = {"export_paths": exports}
            for table, field in (("movie_result_pin", "movie_revisions"),
                                 ("ass_result_pin", "ass_revisions")):
                details[identity][field] = [row[0] for row in db.execute(
                    f"SELECT revision FROM {table} WHERE result=? ORDER BY revision", (result,),
                )] if table in tables else []
    return details


def _scene_label(scene, display_name):
    return f"{display_name or scene['title']} · {scene['start_seconds']}–{scene['end_seconds']} sec"


def _hidden(data, trash):
    tagged = {(row["kind"], row["item_id"]) for row in trash}
    scenes = {row["scene_id"] for row in data["directed_scenes"]
              if ("scene", row["scene_id"]) in tagged or ("preparation", row.get("preparation_id")) in tagged}
    runs = {run["model_run_id"] for scene in data["directed_scenes"] for run in scene["runs"]
            if scene["scene_id"] in scenes or ("dsa", run["model_run_id"]) in tagged}
    scans = {identity for kind, identity in tagged if kind == "pass1"}
    revisions = {row["block_builder_revision_id"] for row in data["block_builder_revisions"]
                 if ("editorial", row["block_builder_revision_id"]) in tagged
                 or row.get("review_scope_id") in scenes or row.get("model_run_id") in runs
                 or row.get("scan_id") in scans}
    pass2 = {row["run_id"] for row in data["native_pass2"]
             if ("pass2", row["run_id"]) in tagged or row["revision_id"] in revisions}
    return scenes, runs, scans, revisions, pass2


@read_snapshot
def dashboard_catalog(db, asset_root, *, hide_frame_artifacts=False):
    data = list_project(db, asset_root)
    if hide_frame_artifacts:
        # An acquisition can be deleted while its reusable frame asset remains.
        data["artifacts"] = [
            row for row in data["artifacts"] if row["role"] != "dsa_frame" and not row["acquisition_id"]
        ]
    trash = _entries(db, data["project"]["project_id"])
    if not trash:
        return data
    scenes, runs, scans, revisions, pass2 = _hidden(data, trash)
    preparations = {row["item_id"] for row in trash if row["kind"] == "preparation"}
    results = {row.get("result_id") for row in data["native_pass2"] if row["run_id"] in pass2}
    hidden = runs | scans | pass2 | preparations
    data.update(
        trash=trash, trash_blockers=_blockers(data, trash), hidden_activity_ids=sorted(hidden),
        trash_purge_details=_purge_details(db, data, trash),
        directed_scenes=[dict(scene, runs=[run for run in scene["runs"] if run["model_run_id"] not in runs])
                         for scene in data["directed_scenes"] if scene["scene_id"] not in scenes],
        scene_preparations=[row for row in data["scene_preparations"] if row["preparation_id"] not in preparations],
        native_pass1=[row for row in data["native_pass1"] if row["scan_id"] not in scans],
        pass1_scans=[row for row in data["pass1_scans"] if row["run_key"] not in scans],
        block_builder_revisions=[row for row in data["block_builder_revisions"]
                                 if row["block_builder_revision_id"] not in revisions],
        native_pass2=[row for row in data["native_pass2"] if row["run_id"] not in pass2],
        pass2_runs=[row for row in data["pass2_runs"] if row["block_builder_revision_id"] not in revisions],
        pass2_results=[row for row in data["pass2_results"] if row["result_id"] not in results
                       and row["block_builder_revision_id"] not in revisions],
        operations=[row for row in data["operations"] if row["operation_id"] not in hidden],
    )
    return data


@read_snapshot
def dashboard_activity(db):
    project_id = db.execute("SELECT project_id FROM project").fetchone()[0]
    return {"runs": native_activity(db), "trash": _entries(db, project_id)}


def set_trashed(db, asset_root, project_id, kind, item_id, *, trashed):
    if type(trashed) is not bool or not isinstance(kind, str) or not isinstance(item_id, str):
        raise ValueError("Select an item to move or restore")
    with _write_scope(db):
        if not trashed:
            if any(row["kind"] == kind and row["item_id"] == item_id for row in _entries(db, project_id)):
                db.execute("DELETE FROM dashboard_trash WHERE project_id=? AND kind=? AND item_id=?",
                           (project_id, kind, item_id))
            return
        data = list_project(db, asset_root, project_id)
        label = next((label for item_kind, identity, label in _items(data)
                      if (item_kind, identity) == (kind, item_id)), None)
        if label is None:
            raise ValueError("Select a saved scene or run in this project")
        entry = {"kind": kind, "item_id": item_id, "label": label}
        _, runs, scans, revisions, pass2 = _hidden(data, [entry])
        affected_results = {row.get("result_id") for row in data["native_pass2"]
                            if row["run_id"] in pass2}
        for table, name in (("movie_result_pin", "Movie EDL"), ("ass_result_pin", "Movie ASS")):
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (table,)).fetchone():
                continue
            for revision, result, builder in db.execute(f"""
                SELECT revision,result,block_builder_revision_id FROM {table}
                JOIN pass2_editorial_result ON result_id=result
            """):
                if result in affected_results or builder in revisions:
                    raise ValueError(f"Saved {name} revision {revision} requires this work")
        affected = runs | scans | pass2 | {item_id}
        activity = native_activity(db)
        if any(row["status"] == "running" and (
            row.get("model_run_id") or row.get("scan_id") or row.get("run_id") or row.get("preparation_id")
        ) in affected for row in activity):
            raise OperationConflictError("Stop the running work before moving it to Trash")
        if any(row["run_key"] in affected and row["status"] == "running" for row in data["pass1_scans"]) or any(
            run["model_run_id"] in affected and run["status"] == "running"
            for scene in data["directed_scenes"] for run in scene["runs"]
        ):
            raise OperationConflictError("Stop the running work before moving it to Trash")
        db.execute("""
            CREATE TABLE IF NOT EXISTS dashboard_trash(
                project_id TEXT NOT NULL REFERENCES project(project_id),
                kind TEXT NOT NULL, item_id TEXT NOT NULL, label TEXT NOT NULL,
                PRIMARY KEY(project_id,kind,item_id)
            )
        """)
        db.execute("""
            INSERT INTO dashboard_trash VALUES (?,?,?,?)
            ON CONFLICT(project_id,kind,item_id) DO NOTHING
        """, (project_id, kind, item_id, label))
