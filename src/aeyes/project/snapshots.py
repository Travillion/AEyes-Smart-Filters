"""Explicit, disposable snapshots owned by one interface and acquisition."""

from fractions import Fraction
from hashlib import sha256

from .frame_cache import delete_frame, frame_locator, load_frame, save_frame
from .frame_recovery import (
    RegeneratedImage,
    ReviewSourceVerifier,
    frame_image_identity,
    regenerate_frame_image,
)
from .native_worker import native_worker, request_cancellation
from .paths import managed_asset_root
from .progress import check_cancelled
from .source import _write_scope


def _snapshot_pin(db, scope, acquisition_id):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='review_snapshot'").fetchone():
        return db.execute("""
            SELECT digest,decoder FROM review_snapshot WHERE scope=? AND acquisition_id=?
        """, (scope, acquisition_id)).fetchone()
    return None


def _snapshot_file(db, scope, acquisition_id):
    row, _, original = frame_image_identity(db, acquisition_id)
    pin = _snapshot_pin(db, scope, acquisition_id)
    namespace = f"display:{scope}:{acquisition_id}" if pin else row["source_revision_id"]
    digest = pin["digest"] if pin else original
    return row, original, namespace, digest


def snapshot_available(db, scope, acquisition_id):
    _, _, namespace, digest = _snapshot_file(db, scope, acquisition_id)
    root = managed_asset_root(db)
    if not digest or root is None:
        return False
    path = root / frame_locator(namespace, digest)
    return path.is_file() or path.with_name("recovered-" + path.name).is_file()


def snapshot_image(db, scope, acquisition_id, *, review_run=None):
    row, original, namespace, digest = _snapshot_file(db, scope, acquisition_id)
    root = managed_asset_root(db)
    payload = load_frame(root, namespace, digest) if digest else None
    # Borrow only a verified display copy for the same acquisition. A null
    # Block Builder pin is an explicit deletion and must suppress fallback.
    if payload is None and review_run and scope.startswith("dsa-blocks:"):
        if digest is None and _snapshot_pin(db, scope, acquisition_id) is not None:
            return None
        review_scope = f"dsa-review:{review_run}"
        pin = _snapshot_pin(db, review_scope, acquisition_id)
        if pin and pin["digest"]:
            digest = pin["digest"]
            payload = load_frame(root, f"display:{review_scope}:{acquisition_id}", digest)
    if payload is None:
        return None
    return _image_record(db, acquisition_id, row, original, digest, payload)


def archived_snapshot(db, scope, acquisition_id, archive_image, archive_root):
    """Display a linked legacy archive image only while its original bytes are available."""
    if _snapshot_pin(db, scope, acquisition_id) is not None:
        return None
    row, _, original = frame_image_identity(db, acquisition_id)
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


@native_worker("scope", request_name="request_id")
def update_snapshots(db, scope, acquisitions, action, *, decoder="d3d11va", progress=None,
                     display_ids=None, request_id=None, review_run=None):
    """Update only the view-owned copies selected by a validated caller."""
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
    with _write_scope(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS review_snapshot (
                scope TEXT NOT NULL,
                acquisition_id TEXT NOT NULL REFERENCES frame_acquisition(acquisition_id),
                digest TEXT, decoder TEXT,
                PRIMARY KEY(scope, acquisition_id)
            )
        """)
    selected = list(dict.fromkeys(acquisitions))
    if action == "regenerate":
        missing = []
        for acquisition in selected:
            check_cancelled()
            if snapshot_image(db, scope, acquisition, review_run=review_run) is None:
                missing.append(acquisition)
        selected = missing
        if progress is not None:
            progress({"type": "progress", "completed": 0, "total": len(selected), "ids": []})
    changed = 0
    with ReviewSourceVerifier() as verifier:
        for acquisition in selected:
            check_cancelled()
            namespace = f"display:{scope}:{acquisition}"
            pin = _snapshot_pin(db, scope, acquisition)
            if action == "delete":
                if pin and not pin["digest"]:
                    continue
                if pin and pin["digest"]:
                    delete_frame(root, namespace, pin["digest"])
                digest = None
            else:
                image = regenerate_frame_image(db, acquisition, review_source=verifier,
                                               decoder_override=decoder)
                check_cancelled()
                save_frame(root, namespace, image.payload)
                digest = image.sha256
                if load_frame(root, namespace, digest) is None:
                    raise OSError("Unable to read the regenerated snapshot from project assets")
            with _write_scope(db):
                db.execute("""
                    INSERT INTO review_snapshot VALUES (?,?,?,?)
                    ON CONFLICT(scope,acquisition_id) DO UPDATE SET
                        digest=excluded.digest,decoder=excluded.decoder
                """, (scope, acquisition, digest, decoder if digest else None))
            changed += 1
            if progress is not None and action == "regenerate":
                ids = display_ids.get(acquisition, [acquisition]) if display_ids is not None else [acquisition]
                progress({"type": "progress", "completed": changed, "total": len(selected), "ids": ids})
    return {"changed": changed}
