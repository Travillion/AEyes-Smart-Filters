"""Explicit, disposable snapshots shared by canonical frame across project interfaces."""

import json
from collections import defaultdict
from fractions import Fraction
from hashlib import sha256

from .frame_cache import delete_frame, frame_locator, load_frame, save_frame
from .frame_recovery import (
    RegeneratedImage,
    ReviewSourceVerifier,
    frame_image_identity,
    regenerate_frame_image,
)
from .native_worker import native_operation_lock, native_worker, request_cancellation
from .paths import managed_asset_root
from .progress import check_cancelled
from .source import _write_scope


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone()


def _pin(db, frame):
    if _has_table(db, "frame_snapshot"):
        return db.execute("SELECT digest FROM frame_snapshot WHERE frame_id=?", (frame,)).fetchone()
    return None


def _legacy_files(db, frame):
    """Older display copies remain readable until an explicit frame deletion."""
    if _has_table(db, "review_snapshot"):
        for scope, acquisition, digest in db.execute("""
            SELECT scope, acquisition_id, digest FROM review_snapshot
            JOIN frame_acquisition USING(acquisition_id)
            WHERE frame_id=? AND digest IS NOT NULL ORDER BY scope,acquisition_id
        """, (frame,)):
            yield f"display:{scope}:{acquisition}", digest


def _candidates(db, row, original):
    frame = row["frame_id"]
    source = row["source_revision_id"]
    pin = _pin(db, frame)
    if pin is not None:
        if pin[0] is None:
            return
        yield source, pin[0]
    if original and (pin is None or original != pin[0]):
        yield source, original
    yield from _legacy_files(db, frame)
    # Another scene or workflow may have prepared this exact stream frame.
    for (other,) in db.execute("""
        SELECT acquisition_id FROM frame_acquisition WHERE frame_id=?
        AND acquisition_id<>? AND status='acquired' ORDER BY acquisition_id
    """, (frame, row["acquisition_id"])):
        _, _, digest = frame_image_identity(db, other)
        if digest and digest != original:
            yield source, digest


def snapshot_available(db, scope, acquisition_id):
    row, _, original = frame_image_identity(db, acquisition_id)
    root = managed_asset_root(db)
    if root is not None:
        for namespace, digest in _candidates(db, row, original):
            path = root / frame_locator(namespace, digest)
            if path.is_file() or path.with_name("recovered-" + path.name).is_file():
                return True
    return False


def snapshot_image(db, scope, acquisition_id):
    row, _, original = frame_image_identity(db, acquisition_id)
    root = managed_asset_root(db)
    for namespace, digest in _candidates(db, row, original):
        payload = load_frame(root, namespace, digest)
        if payload is not None:
            return _image_record(db, acquisition_id, row, original, digest, payload)
    return None


def archived_snapshot(db, scope, acquisition_id, archive_image, archive_root):
    """Display a linked legacy archive image only while its original bytes are available."""
    row, _, original = frame_image_identity(db, acquisition_id)
    if _pin(db, row["frame_id"]) is not None:
        return None
    try:
        path = archive_image.resolve(strict=True)
        if not path.is_relative_to(archive_root.resolve(strict=True)):
            return None
        payload = path.read_bytes()
    except OSError:
        return None
    if original is None or sha256(payload).hexdigest() != original:
        return None
    return _image_record(db, acquisition_id, row, original, original, payload)


def _image_record(db, acquisition_id, row, original, digest, payload):
    base = db.execute("SELECT time_base_num,time_base_den FROM video_stream WHERE stream_id=?",
                      (row["stream_id"],)).fetchone()
    return RegeneratedImage(acquisition_id, row["frame_id"], row["pts"], Fraction(*base),
                            original, digest, payload)


def stop_snapshot_update(db, scope, request_id):
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("Select the running snapshot request to stop")
    request_cancellation(db, scope, request_id=request_id)
    return {"stopping": True}


def _prepared_files(db, source):
    """Index prepared JPEG owners once per deletion, including Pass 1 submission pins."""
    files = defaultdict(set)
    for frame, digest in db.execute("""
        SELECT a.frame_id, t.sha256 FROM frame_acquisition a JOIN artifact t USING(artifact_id)
        WHERE a.source_revision_id=? AND t.role='dsa_frame' AND t.sha256 IS NOT NULL
    """, (source,)):
        files[frame].add(digest)
    # Fetch each potentially large model request just once, even for long windows.
    for request, bindings in db.execute("""
        SELECT i.request_json, json_group_array(json_array(
            a.frame_id, json_extract(a.normalization_json,'$.frame_id')))
        FROM model_invocation i JOIN invocation_frame f USING(invocation_id)
        JOIN frame_acquisition a USING(acquisition_id)
        WHERE a.source_revision_id=? AND json_extract(a.normalization_json,'$.pass1_native_image') IS NOT NULL
        GROUP BY i.invocation_id
    """, (source,)):
        check_cancelled()
        attempt = json.loads(request)
        submitted = {item["frame_id"]: digest for item, digest in zip(
            attempt["submitted_frames"], attempt["submission"]["image_sha256"], strict=True
        )}
        for frame, label in json.loads(bindings):
            files[frame].add(submitted[label])
    if _has_table(db, "frame_snapshot"):
        for frame, digest in db.execute("""
            SELECT frame_id,digest FROM frame_snapshot JOIN canonical_frame USING(frame_id)
            WHERE source_revision_id=? AND digest IS NOT NULL
        """, (source,)):
            files[frame].add(digest)
    return files


def _delete(db, root, selected):
    """Remove managed bytes only when the last distinct frame releases them."""
    changed = 0
    with _write_scope(db):
        if managed_asset_root(db) != root:
            raise ValueError("Project assets moved. Reopen and try again.")
        for source, frames in selected.items():
            files = _prepared_files(db, source)
            deleted = {row[0] for row in db.execute(
                "SELECT frame_id FROM frame_snapshot WHERE digest IS NULL"
            )}
            retained = {digest for frame, digests in files.items()
                        if frame not in frames and frame not in deleted for digest in digests}
            for frame in frames:
                check_cancelled()
                for namespace, digest in _legacy_files(db, frame):
                    delete_frame(root, namespace, digest)
                if _has_table(db, "review_snapshot"):
                    db.execute("""DELETE FROM review_snapshot WHERE acquisition_id IN
                        (SELECT acquisition_id FROM frame_acquisition WHERE frame_id=?)""", (frame,))
                db.execute("INSERT INTO frame_snapshot VALUES (?,NULL,NULL) ON CONFLICT(frame_id) "
                           "DO UPDATE SET digest=NULL,decoder=NULL", (frame,))
                changed += frame not in deleted
            for digest in {d for frame in frames for d in files[frame]} - retained:
                check_cancelled()
                delete_frame(root, source, digest)
    return {"changed": changed}


def _install_snapshot_table(db):
    db.execute("CREATE INDEX IF NOT EXISTS snapshot_frame_lookup ON frame_acquisition(frame_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS frame_snapshot (
        frame_id TEXT PRIMARY KEY NOT NULL REFERENCES canonical_frame(frame_id),
        digest TEXT, decoder TEXT
    )""")


@native_worker("scope", request_name="request_id")
def update_snapshots(db, scope, acquisitions, action, *, decoder="d3d11va", progress=None,
                     display_ids=None, request_id=None):
    """The scope owns cancellation. The canonical frame owns snapshot availability."""
    if action not in {"regenerate", "delete"} or decoder not in {"d3d11va", "software"}:
        raise ValueError("Select a snapshot action and decoder")
    view, _, owner = scope.partition(":")
    if (view in {"dsa-review", "dsa-blocks"} and owner.startswith("dsa-native-run:")
            and not db.execute("SELECT 1 FROM model_run WHERE model_run_id=?", (owner,)).fetchone()):
        raise ValueError("This analysis run has been deleted")
    if (view == "dsa-blocks" and owner.startswith("dsa-block-revision-v1:")
            and not db.execute("SELECT 1 FROM block_builder_revision WHERE block_builder_revision_id=?",
                               (owner,)).fetchone()):
        raise ValueError("This Block Builder revision has been deleted")
    if (view == "pass1-review" and owner.startswith("pass1-native:")
            and not db.execute("SELECT 1 FROM project_operation WHERE operation_id=?", (owner,)).fetchone()):
        raise ValueError("This Pass 1 scan has been deleted")
    if progress is not None and request_id:
        progress({"type": "started"})
    root = managed_asset_root(db)
    if root is None:
        raise ValueError("Snapshot management requires a project assets folder")
    with native_operation_lock(db, "project-frame-snapshots"):
        with _write_scope(db):
            _install_snapshot_table(db)
        selected = defaultdict(dict)
        ids = defaultdict(list)
        for acquisition in dict.fromkeys(acquisitions):
            check_cancelled()
            row, _, _ = frame_image_identity(db, acquisition)
            frame = row["frame_id"]
            selected[row["source_revision_id"]].setdefault(frame, acquisition)
            ids[frame].extend((display_ids or {}).get(acquisition, [acquisition]))
        if action == "delete":
            return _delete(db, root, selected)

        missing = []
        for source, frames in selected.items():
            for frame, acquisition in frames.items():
                check_cancelled()
                if snapshot_image(db, scope, acquisition) is None:
                    missing.append((source, frame, acquisition))
        if progress is not None:
            progress({"type": "progress", "completed": 0, "total": len(missing), "ids": []})
        with ReviewSourceVerifier() as verifier:
            for completed, (source, frame, acquisition) in enumerate(missing, 1):
                check_cancelled()
                image = regenerate_frame_image(db, acquisition, review_source=verifier,
                                               decoder_override=decoder)
                check_cancelled()
                if image.frame_id != frame:
                    raise ValueError("Regenerated snapshot belongs to another frame")
                with _write_scope(db):
                    if managed_asset_root(db) != root:
                        raise ValueError("Project assets moved. Reopen and try again.")
                    save_frame(root, source, image.payload)
                    if load_frame(root, source, image.sha256) is None:
                        raise OSError("Unable to read the regenerated snapshot from project assets")
                    db.execute("""
                        INSERT INTO frame_snapshot VALUES (?,?,?)
                        ON CONFLICT(frame_id) DO UPDATE SET digest=excluded.digest,decoder=excluded.decoder
                    """, (frame, image.sha256, decoder))
                if progress is not None:
                    progress({"type": "progress", "completed": completed, "total": len(missing),
                              "ids": list(dict.fromkeys(ids[frame]))})
        return {"changed": len(missing)}
