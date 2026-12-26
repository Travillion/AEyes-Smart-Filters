"""Explicit deletion of isolated native work from dashboard Trash."""

from contextlib import ExitStack, contextmanager
from sqlite3 import IntegrityError

from .backup import protect_project_database
from .dashboard_trash import _entries
from .database import _statements, reference_schema
from .dsa_editorial import _SCHEMA as _EDITORIAL_SCHEMA
from .dsa_editorial import retire_revision_number
from .dsa_evidence import _SCHEMA as _DSA_SCHEMA
from .dsa_native import _load_scene
from .dsa_writer import _id
from .frame_cache import delete_frame
from .native_worker import native_operation_lock
from .operations import OperationConflictError
from .pass2_evidence import _extension_catalog
from .paths import managed_asset_root
from .source import _write_scope


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone() is not None


@contextmanager
def _allow_deletes(db, guards):
    """Suspend only verified delete guards inside the purge transaction."""
    expected = {name: sql for (kind, name), sql in reference_schema()[0].items() if kind == "trigger"}
    expected.update(_extension_catalog())
    expected.update({
        sql.split()[5]: sql.strip().rstrip(";").replace(" IF NOT EXISTS", "", 1)
        for sql in _statements(_DSA_SCHEMA + _EDITORIAL_SCHEMA) if sql.startswith("CREATE TRIGGER")
    })
    restore = []
    for name in guards:
        for schema in ("main", "temp"):
            row = db.execute(f"SELECT sql FROM {schema}.sqlite_schema WHERE type='trigger' AND name=?",
                             (name,)).fetchone()
            if row is None:
                continue
            if row[0] != expected[name]:
                raise ValueError("The project has a modified deletion guard")
            db.execute(f"DROP TRIGGER {schema}.{name}")
            restore.append(row[0] if schema == "main" else row[0].replace("CREATE TRIGGER", "CREATE TEMP TRIGGER", 1))
            break
        else:
            raise ValueError("The project is missing a required deletion guard")
    yield
    for statement in restore:
        db.execute(statement)


_MODEL_GUARDS = (
    "model_assessment_immutable_delete_guard", "run_coverage_immutable_delete",
    "invocation_frame_immutable_delete", "model_invocation_immutable_delete", "model_run_immutable_delete",
)
_FRAME_SET_GUARDS = ("frame_set_member_draft_delete", "frame_set_sealed_delete_guard")
_OPERATION_GUARDS = ("project_operation_immutable_delete", "dsa_original_evidence_delete")
_NATIVE_OPERATIONS = {"pass1": "pass1_native.scan", "pass2": "dsa_native.pass2",
                      "preparation": "dsa_native.prepare", "scene": "dsa_native.prepare"}


def _operation(db, project, kind, identity):
    row = db.execute("""
        SELECT operation_id,json_extract(state_json,'$.result_id') AS result_id,
               json_extract(state_json,'$.scene_id') AS scene_id
        FROM project_operation WHERE project_id=? AND operation_type=? AND
            CASE WHEN ?='scene' THEN json_extract(state_json,'$.scene_id') ELSE operation_id END=?
    """, (project, _NATIVE_OPERATIONS[kind], kind, identity)).fetchone()
    if row is None:
        raise ValueError("Permanent deletion is available for database-native work")
    return row


def _delete_model_run(db, identity):
    db.execute("""
        DELETE FROM model_assessment WHERE invocation_frame_id IN (
            SELECT invocation_frame_id FROM invocation_frame JOIN model_invocation USING(invocation_id)
            WHERE model_run_id=?
        )
    """, (identity,))
    db.execute("DELETE FROM run_frame_coverage WHERE model_run_id=?", (identity,))
    db.execute("""
        DELETE FROM invocation_frame WHERE invocation_id IN (
            SELECT invocation_id FROM model_invocation WHERE model_run_id=?
        )
    """, (identity,))
    db.execute("DELETE FROM model_invocation WHERE model_run_id=?", (identity,))
    db.execute("DELETE FROM model_run WHERE model_run_id=?", (identity,))


def _delete_frame_set(db, identity):
    db.execute("DELETE FROM frame_set_member WHERE frame_set_id=?", (identity,))
    db.execute("DELETE FROM frame_set WHERE frame_set_id=?", (identity,))


def _take_snapshots(db, locks, scopes):
    for scope in scopes:
        locks.enter_context(native_operation_lock(db, scope))
    if not _has_table(db, "review_snapshot"):
        return []
    snapshots = []
    for scope in scopes:
        snapshots.extend((f"display:{scope}:{acquisition}", digest) for acquisition, digest in db.execute("""
            SELECT acquisition_id,digest FROM review_snapshot WHERE scope=? AND digest IS NOT NULL
        """, (scope,)))
        db.execute("DELETE FROM review_snapshot WHERE scope=?", (scope,))
    return snapshots


def _delete_dsa_run(db, project, identity, locks):
    row = db.execute("""
        SELECT dsa_request_id FROM model_run WHERE model_run_id=? AND project_id=? AND workflow_type='dsa'
        AND json_extract(configuration_json,'$.native_version')=1
    """, (identity, project)).fetchone()
    if row is None or row["dsa_request_id"] != identity:
        raise ValueError("Permanent deletion is available for database-native work")
    if _has_table(db, "dsa_editorial_revision") and db.execute(
        "SELECT 1 FROM dsa_editorial_revision WHERE model_run_id=?", (identity,),
    ).fetchone():
        raise OperationConflictError("A saved Block Builder revision still uses this analysis run")
    snapshots = _take_snapshots(db, locks, (f"dsa-review:{identity}", f"dsa-blocks:{identity}"))
    with _allow_deletes(db, (*_MODEL_GUARDS, "dsa_request_delete_guard", "dsa_original_evidence_delete")):
        _delete_model_run(db, identity)
        db.execute("DELETE FROM dsa_request WHERE dsa_request_id=?", (identity,))
        db.execute("DELETE FROM dsa_original_evidence WHERE owner_id=?", (identity,))
    return snapshots


def _delete_scene(db, project, identity, review_count):
    scene, _, frames = _load_scene(db, project, identity)
    if db.execute("SELECT 1 FROM dsa_request WHERE input_frame_set_id=?", (scene["frame_set_id"],)).fetchone():
        raise OperationConflictError("Delete the scene’s analysis runs before deleting the scene")
    count = db.execute("SELECT count(*) FROM human_assessment WHERE review_scope_id=?", (identity,)).fetchone()[0]
    if count != review_count:
        raise OperationConflictError("Review the scene’s saved human review records in Trash and confirm their deletion")
    guards = (*_FRAME_SET_GUARDS, "frame_acquisition_delete_guard",
              "review_scope_immutable_delete_guard", "dsa_original_evidence_delete")
    if count:
        guards = (*guards, "human_assessment_immutable_delete_guard")
    with _allow_deletes(db, guards):
        if count:
            db.execute("DELETE FROM human_assessment WHERE review_scope_id=?", (identity,))
        db.executemany("DELETE FROM frame_acquisition WHERE acquisition_id=?",
                       ((acquisition,) for _, acquisition in frames.values()))
        _delete_frame_set(db, scene["frame_set_id"])
        db.execute("DELETE FROM review_scope WHERE review_scope_id=?", (identity,))
        db.execute("DELETE FROM dsa_original_evidence WHERE owner_id=?", (identity,))
        if _has_table(db, "dsa_registered_scene_display_name"):
            db.execute("DELETE FROM dsa_registered_scene_display_name WHERE project_id=? AND scene_id=?",
                       (project, identity))


def _delete_pass1_projections(db, project, identity):
    if db.execute("""
        SELECT 1 FROM dsa_original_evidence WHERE name='pass1-editorial'
        AND json_extract(CAST(payload AS TEXT),'$.handoff.scan_id')=?
    """, (identity,)).fetchone():
        raise OperationConflictError("A saved Block Builder revision still uses this Pass 1 scan")
    windows = db.execute("""
        SELECT model_run_id,pass1_scan_id,input_frame_set_id FROM model_run
        WHERE project_id=? AND workflow_type='pass1' AND json_extract(configuration_json,'$.legacy_run_key')=?
    """, (project, identity)).fetchall()
    if not windows:
        return
    with _allow_deletes(db, (*_MODEL_GUARDS, *_FRAME_SET_GUARDS,
                            "pass1_scan_delete_guard", "frame_acquisition_delete_guard")):
        for run, scan, frame_set in windows:
            acquisitions = db.execute("""
                SELECT DISTINCT acquisition_id FROM invocation_frame JOIN model_invocation USING(invocation_id)
                WHERE model_run_id=? AND acquisition_id IS NOT NULL
            """, (run,)).fetchall()
            _delete_model_run(db, run)
            db.execute("DELETE FROM pass1_scan WHERE pass1_scan_id=?", (scan,))
            _delete_frame_set(db, frame_set)
            db.executemany("DELETE FROM frame_acquisition WHERE acquisition_id=?", acquisitions)


def _delete_editorial(db, project, identity, locks):
    row = db.execute("""
        SELECT handoff_id,range_revision_id,revision_number FROM block_builder_revision JOIN handoff USING(handoff_id)
        WHERE block_builder_revision_id=? AND project_id=?
    """, (identity, project)).fetchone()
    if row is None:
        raise ValueError("Select a saved Block Builder revision")
    pass1 = db.execute("""
        SELECT json_extract(CAST(payload AS TEXT),'$.handoff.model_run_id')
        FROM dsa_original_evidence WHERE owner_id=? AND kind='run' AND name='pass1-editorial'
    """, (identity,)).fetchone()
    native_dsa = _has_table(db, "dsa_editorial_revision") and db.execute("""
        SELECT review_scope_id FROM dsa_editorial_revision JOIN model_run USING(model_run_id)
        WHERE block_builder_revision_id=? AND json_extract(configuration_json,'$.native_version')=1
    """, (identity,)).fetchone()
    if not (pass1 or native_dsa):
        raise ValueError("Permanent deletion is available for database-native work")
    if db.execute("""
        SELECT 1 FROM project_operation WHERE project_id=? AND operation_type='dsa_native.pass2'
        AND json_extract(state_json,'$.revision_id')=?
    """, (project, identity)).fetchone():
        raise OperationConflictError("Delete the Pass 2 runs that use this Block Builder revision first")
    snapshots = _take_snapshots(db, locks, (f"dsa-blocks:{identity}",)) if native_dsa else []
    guards = ("finalized_decision_immutable_delete", "finalized_block_builder_immutable_delete",
              "ready_handoff_immutable_delete", "handoff_frame_ready_delete", "handoff_range_ready_delete",
              "range_selection_revision_immutable_delete_guard", "range_selection_entry_immutable_delete_guard",
              "dsa_original_evidence_delete")
    if native_dsa:
        guards = (*guards, "dsa_editorial_revision_delete")
    handoff = row["handoff_id"]
    retire_revision_number(db, (pass1 or native_dsa)[0], row["revision_number"])
    with _allow_deletes(db, guards):
        if native_dsa:
            db.execute("DELETE FROM dsa_editorial_revision WHERE block_builder_revision_id=?", (identity,))
        db.execute("DELETE FROM block_builder_decision WHERE block_builder_revision_id=?", (identity,))
        db.execute("DELETE FROM block_builder_revision WHERE block_builder_revision_id=?", (identity,))
        db.execute("DELETE FROM dsa_original_evidence WHERE owner_id=?", (identity,))
        if not db.execute("SELECT 1 FROM block_builder_revision WHERE handoff_id=?", (handoff,)).fetchone():
            db.execute("DELETE FROM handoff_frame_range WHERE handoff_id=?", (handoff,))
            db.execute("DELETE FROM handoff_frame WHERE handoff_id=?", (handoff,))
            db.execute("DELETE FROM handoff WHERE handoff_id=?", (handoff,))
            range_revision = _id("range", handoff)
            if row["range_revision_id"] == range_revision and not db.execute(
                "SELECT 1 FROM handoff WHERE range_revision_id=?", (range_revision,),
            ).fetchone():
                db.execute("DELETE FROM range_selection_entry WHERE range_revision_id=?", (range_revision,))
                db.execute("DELETE FROM range_selection_revision WHERE range_revision_id=?", (range_revision,))
                db.execute("DELETE FROM range_selection WHERE range_selection_id=?", (_id("selection", handoff),))
    return snapshots


def _remove_export_listings(db, result, export_count):
    if _has_table(db, "movie_result_pin"):
        pins = [str(row[0]) for row in db.execute(
            "SELECT revision FROM movie_result_pin WHERE result=? ORDER BY revision", (result,),
        )]
        if pins:
            raise OperationConflictError(f"Saved Movie EDL revisions {', '.join(pins)} require this Pass 2 result")
    count = (db.execute("SELECT count(*) FROM dashboard_export WHERE result_id=?", (result,)).fetchone()[0]
             if _has_table(db, "dashboard_export") else 0)
    if count != export_count:
        raise OperationConflictError("Review the export listings in Trash and confirm their removal")
    if count:
        db.execute("DELETE FROM dashboard_export WHERE result_id=?", (result,))


def purge_trash_item(db, project, kind, identity, *, confirmed, review_count=0, export_count=0):
    """Delete one explicitly confirmed native item and its exclusively scoped display copies."""
    if confirmed is not True or not isinstance(identity, str) or not isinstance(kind, str):
        raise ValueError("Confirm permanent deletion of the selected Trash item")
    if kind not in {*_NATIVE_OPERATIONS, "dsa", "editorial"}:
        raise ValueError("Select a saved scene or run in Trash")
    if type(review_count) is not int or review_count < 0 or type(export_count) is not int or export_count < 0:
        raise ValueError("Confirm the displayed review and export counts")
    # Validate membership before creating an operation lock for a client-supplied ID.
    if (kind, identity) not in {(row["kind"], row["item_id"]) for row in _entries(db, project)}:
        raise ValueError("Select a saved scene or run in Trash")
    if db.in_transaction:
        raise ValueError("Permanent deletion requires a fresh project transaction")
    try:
        with ExitStack() as locks, _write_scope(db):
            locks.enter_context(native_operation_lock(db, identity))
            if (kind, identity) not in {(row["kind"], row["item_id"]) for row in _entries(db, project)}:
                raise ValueError("Select a saved scene or run in Trash")
            backup = protect_project_database(db, project)
            snapshots = []
            if kind == "dsa":
                snapshots = _delete_dsa_run(db, project, identity, locks)
            elif kind == "editorial":
                snapshots = _delete_editorial(db, project, identity, locks)
            else:
                operation = _operation(db, project, kind, identity)
                owner = operation["operation_id"]
                if owner != identity:
                    locks.enter_context(native_operation_lock(db, owner))
                if kind in {"scene", "preparation"} and operation["scene_id"]:
                    _delete_scene(db, project, operation["scene_id"], review_count)
                if kind == "pass1":
                    snapshots = _take_snapshots(db, locks, (f"pass1-review:{identity}",))
                    _delete_pass1_projections(db, project, identity)
                guards = _OPERATION_GUARDS
                result = operation["result_id"] if kind == "pass2" else None
                if result:
                    if not db.execute("""
                        SELECT 1 FROM pass2_editorial_result WHERE result_id=?
                        AND json_extract(result_json,'$.workflow.manifest.run_id')=?
                    """, (result, identity)).fetchone():
                        raise ValueError("Pass 2 result differs from its saved run")
                    _remove_export_listings(db, result, export_count)
                    guards = (*guards, "pass2_editorial_result_delete")
                with _allow_deletes(db, guards):
                    if result:
                        db.execute("DELETE FROM pass2_editorial_result WHERE result_id=?", (result,))
                    db.execute("DELETE FROM dsa_original_evidence WHERE owner_id=?", (owner,))
                    db.execute("DELETE FROM project_operation WHERE operation_id=?", (owner,))
                # A draft previously moved to Trash may also have finished preparation.
                db.execute("DELETE FROM dashboard_trash WHERE project_id=? AND kind='preparation' AND item_id=?",
                           (project, owner))
                if operation["scene_id"]:
                    db.execute("DELETE FROM dashboard_trash WHERE project_id=? AND kind='scene' AND item_id=?",
                               (project, operation["scene_id"]))
            db.execute("DELETE FROM dashboard_trash WHERE project_id=? AND kind=? AND item_id=?",
                       (project, kind, identity))
            if snapshots:
                root = managed_asset_root(db)
                if root is None or not root.is_dir():
                    raise ValueError("Relink the assets folder before deleting this item’s display images")
                for namespace, digest in snapshots:
                    delete_frame(root, namespace, digest)
        return backup
    except IntegrityError as exc:
        if "FOREIGN KEY" in str(exc):
            raise OperationConflictError("Other saved work still references this item") from exc
        raise
