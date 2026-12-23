"""Pass 2 execution from a sealed database-native DSA editorial revision."""

import json
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from aeyes.analysis.directed_review import HumanFrameDecision
from aeyes.analysis.ollama import LocalOllamaAnalyzer, LocalOllamaError
from aeyes.analysis.pass2_frame_provider import BoundaryFrameError, BoundaryFrameProvider
from aeyes.analysis.pass2_handoff import Pass2Input, _validate_revision_payload
from aeyes.analysis.pass2_models import PASS2_ALGORITHM_VERSION, MovieSourceIdentity
from aeyes.analysis.pass2_orchestrator import (
    PASS2_RUN_SCHEMA_VERSION,
    Pass2RunConfig,
    _configuration_payload,
    _input_identity,
    resolve_pass2_block,
)
from aeyes.analysis.pass2_planner import plan_pass2_boundaries
from aeyes.analysis.pass2_scdet import ScdetBoundaryConfig
from aeyes.analysis.pass2_vision import BoundaryVisionConfig
from aeyes.video.sampler import MediaSamplingError

from .database import read_snapshot
from .dsa_editorial import reopen_dsa_editorial
from .dsa_evidence import latest_original, original, preserve, verify_original
from .dsa_native import _model_digest, _now, _source_location
from .dsa_native_review import open_native_review
from .dsa_parity import _object
from .frame_recovery import regenerate_frame_image
from .hashing import canonical_json_bytes
from .operations import claim_operation, finish_operation, heartbeat_operation
from .pass2_outputs import verify_pass2_source
from .pass2_workflow import _editorial, _result_id, rebuild_qualified_result
from .source import _same_snapshot, _write_scope

_OPERATION = "dsa_native.pass2"
_LEASE_DURATION = 86400


def _load_input(db, database, project_id, revision_id):
    handoff, revision, _, pins = _editorial(db, revision_id)
    if pins["project_id"] != project_id or "review_version" not in handoff:
        raise ValueError("Select a native DSA Block Builder revision from this project")
    session = open_native_review(db, database, project_id, handoff["model_run_id"])
    archive = _object(latest_original(db, handoff["review_scope_id"], "archive"))
    if (not archive["database_sampling"]["primary_video"]
            or archive["sampling"]["decoder"] != "software"):
        raise ValueError("Native Pass 2 requires a primary-stream software DSA scene")
    source, verified = verify_pass2_source(
        db, pins["stream_id"], _source_location(db, pins["source_revision_id"]),
    )
    decisions = {
        frame["legacy_key"]: HumanFrameDecision(frame["legacy_key"], label, "")
        for frame in handoff["frames"]
        if (label := {"FLAG": "flagged", "CLEAR": "cleared"}.get(frame["review_decision"]))
    }
    number = revision["revision"]
    draft = _validate_revision_payload(revision, revision=number, session=session, decisions=decisions)
    movie = MovieSourceIdentity(
        str(source), verified.st_size, verified.st_mtime_ns, archive["movie"]["fingerprint"],
        Decimal(archive["movie"]["duration_seconds"]),
    )
    digest = sha256(canonical_json_bytes(revision)).hexdigest()
    inputs = Pass2Input(None, None, number, digest, session, draft, movie)
    qualification = {"schema_version": 1, "pins": pins, "revision_sha256": digest}
    return inputs, archive, handoff, qualification, verified


def _settings(configuration):
    return Pass2RunConfig(
        decoder="software", cut_preview_padding_seconds=Decimal(configuration["cut_preview"]["padding_seconds"]),
        scdet=ScdetBoundaryConfig(
            threshold=Decimal(configuration["scdet_threshold"]),
            max_frame_gap=configuration["scdet_max_frame_gap"],
            timeout_seconds=configuration["scdet_timeout_seconds"],
        ),
        vision=BoundaryVisionConfig(
            base_url=configuration["vision_base_url"], model=configuration["vision_model"],
            timeout_seconds=configuration["vision_timeout_seconds"],
            image_max_side=configuration["vision_image_max_side"],
            jpeg_quality=configuration["vision_jpeg_quality"],
        ),
    )


def create_native_pass2(db, database, project_id, revision_id, settings):
    """Pin a finalized revision, configuration and stable block plan before execution."""
    if settings.decoder != "software":
        raise ValueError("Native Pass 2 currently uses software decoding")
    LocalOllamaAnalyzer(base_url=settings.vision.base_url, model=settings.vision.model)
    inputs, _, _, qualification, _ = _load_input(db, database, project_id, revision_id)
    boundary_plan = plan_pass2_boundaries(inputs)
    run_id = f"dsa-pass2:{uuid4()}"
    configuration = _configuration_payload(settings)
    snapshot = reopen_dsa_editorial(db, revision_id)
    plan = {
        "authority": "database", "algorithm_version": PASS2_ALGORITHM_VERSION,
        "schema_version": PASS2_RUN_SCHEMA_VERSION, "run_id": run_id,
        "input": _input_identity(inputs), "configuration": configuration,
        "database_editorial": qualification, "block_ids": [block.block_id for block in boundary_plan.blocks],
        "block_thresholds": snapshot["block_thresholds"],
    }
    with _write_scope(db):
        db.execute("""
            INSERT INTO project_operation(operation_id,project_id,operation_type,state_json)
            VALUES (?,?,?,?)
        """, (run_id, project_id, _OPERATION, json.dumps({"revision_id": revision_id})))
        preserve(db, run_id, "run", "pass2-plan", canonical_json_bytes(plan))
    return run_id


def _operation(db, project_id, run_id):
    row = db.execute("""
        SELECT status,attempt_number,state_json FROM project_operation
        WHERE project_id=? AND operation_id=? AND operation_type=?
    """, (project_id, run_id, _OPERATION)).fetchone()
    if row is None:
        raise ValueError("Native Pass 2 run was not found in this project")
    return row


def _claim(db, project_id, run_id):
    with _write_scope(db):
        run = _operation(db, project_id, run_id)
        if run["status"] == "completed":
            return None
        # An explicit resume supersedes a prior worker. Its lease is checked again
        # inside every block and finalization transaction.
        if run["status"] == "running":
            db.execute("""
                UPDATE project_operation SET status='interrupted',lease_owner=NULL,
                    lease_expires_at=NULL,heartbeat_at=NULL WHERE operation_id=?
            """, (run_id,))
        lease = claim_operation(db, run_id, str(uuid4()), lease_seconds=_LEASE_DURATION,
                                resume_validated=True)
        preserve(db, run_id, "run", f"pass2-session-{lease.attempt_number}", canonical_json_bytes({
            "started_at": _now(), "session_number": lease.attempt_number,
        }))
        return lease


def _checkpoint(db, lease):
    heartbeat_operation(db, lease.operation_id, lease.worker_id, attempt_number=lease.attempt_number,
                        lease_seconds=_LEASE_DURATION)


class _PinnedVisionAnalyzer(LocalOllamaAnalyzer):
    """Pin the local model only if the shared boundary engine uses vision."""

    def __init__(self, db, lease, settings):
        super().__init__(
            base_url=settings.base_url, model=settings.model, timeout_seconds=settings.timeout_seconds,
            max_images=3, image_max_side=settings.image_max_side, jpeg_quality=settings.jpeg_quality,
        )
        self.db = db
        self.lease = lease
        self.pin_error = None

    def _request_json(self, method, path, payload=None, *, capture_body=None):
        if method == "POST":
            try:
                digest = _model_digest(self)
            except ValueError as exc:
                raise LocalOllamaError(str(exc)) from exc
            try:
                with _write_scope(self.db):
                    _checkpoint(self.db, self.lease)
                    raw = canonical_json_bytes({"digest": digest})
                    key = self.lease.operation_id
                    if original(self.db, key, "run", "pass2-model-pin") is None:
                        preserve(self.db, key, "run", "pass2-model-pin", raw)
                    else:
                        verify_original(self.db, key, "run", "pass2-model-pin", raw)
            except ValueError as exc:
                self.pin_error = str(exc)
                raise LocalOllamaError(str(exc)) from exc
        return super()._request_json(method, path, payload, capture_body=capture_body)


def _reference_image_loader(db, handoff, source):
    acquisitions = {frame["legacy_key"]: frame["acquisition_id"] for frame in handoff["frames"]}
    cache = {}
    errors = []

    def load(key):
        if key not in cache:
            try:
                image = regenerate_frame_image(db, acquisitions[key], source)
                if not image.matches_original:
                    raise ValueError("Pass 2 reference image differs from its pinned acquisition")
            except (ValueError, OSError, MediaSamplingError) as exc:
                errors.append(exc)
                raise
            cache[key] = image.payload
        return cache[key]

    return load, errors


def _block_checkpoint(db, lease, key, phase, payload):
    with _write_scope(db):
        _checkpoint(db, lease)
        name = f"pass2/{key}" if phase == "completed" else f"pass2/{key}/{lease.attempt_number}/{phase}"
        preserve(db, lease.operation_id, "attempt", name, canonical_json_bytes(payload))


def _completed_workflow(db, run_id, plan):
    payloads = []
    records = {}
    for block_id in plan["block_ids"]:
        raw = original(db, run_id, "attempt", f"pass2/{block_id}")
        if raw is None:
            return None
        payload = _object(raw)
        payloads.append(payload)
        records[block_id] = {
            "status": "completed", "final_cut_interval": payload["final_cut_interval"],
            "sha256": sha256(raw).hexdigest(),
        }
    manifest = {
        **{key: value for key, value in plan.items() if key != "block_ids"},
        "status": "completed", "blocks": records,
    }
    return {"manifest": manifest, "blocks": payloads}


@read_snapshot
def native_pass2_runs(db, project_id, revision_id=None):
    """List stable Pass 2 operations, checkpoint counts and result identities."""
    rows = db.execute("""
        SELECT operation_id,status,state_json FROM project_operation
        WHERE project_id=? AND operation_type=? ORDER BY created_at,operation_id
    """, (project_id, _OPERATION))
    runs = []
    for row in rows:
        identity = row["operation_id"]
        state = json.loads(row["state_json"])
        if revision_id is not None and state["revision_id"] != revision_id:
            continue
        plan = _object(original(db, identity, "run", "pass2-plan"))
        completed = sum(original(db, identity, "attempt", f"pass2/{key}") is not None
                        for key in plan["block_ids"])
        runs.append(dict(state, run_id=identity, status=row["status"],
                         completed_blocks=completed, total_blocks=len(plan["block_ids"])))
    return runs


def execute_native_pass2(db, database, project_id, run_id):
    """Checkpoint each CUT block, then seal one exact result from the committed blocks."""
    if db.in_transaction:
        raise ValueError("Native Pass 2 execution requires an idle connection")
    run = _operation(db, project_id, run_id)
    revision_id = json.loads(run["state_json"])["revision_id"]
    if run["status"] == "completed":
        return json.loads(run["state_json"])
    plan = _object(original(db, run_id, "run", "pass2-plan"))
    inputs, archive, handoff, qualification, before = _load_input(db, database, project_id, revision_id)
    boundary_plan = plan_pass2_boundaries(inputs)
    if (plan["algorithm_version"] != PASS2_ALGORITHM_VERSION
            or plan["input"] != _input_identity(inputs)
            or plan["database_editorial"] != qualification
            or plan["block_ids"] != [block.block_id for block in boundary_plan.blocks]):
        raise ValueError("Pass 2 input changed from the durable plan")
    settings = _settings(plan["configuration"])
    provider = BoundaryFrameProvider(inputs.movie, decoder="software")
    lease = _claim(db, project_id, run_id)
    if lease is None:
        return json.loads(_operation(db, project_id, run_id)["state_json"])

    vision = _PinnedVisionAnalyzer(db, lease, settings.vision)
    error = None
    for block in boundary_plan.blocks:
        if original(db, run_id, "attempt", f"pass2/{block.block_id}") is not None:
            continue
        _block_checkpoint(db, lease, block.block_id, "started", {"started_at": _now()})
        payload = None
        try:
            block_settings = settings
            if block.block_id in plan["block_thresholds"]:
                threshold = Decimal(plan["block_thresholds"][block.block_id])
                block_settings = replace(settings, scdet=replace(settings.scdet, threshold=threshold))
            load_reference, image_errors = _reference_image_loader(db, handoff, inputs.movie.source_path)
            payload = resolve_pass2_block(
                inputs, block, provider, block_settings, vision, retain_model_evidence=True,
                scene_definition=archive["scene"],
                reference_image_loader=load_reference,
                stream_index=archive["database_sampling"]["stream_index"],
            )
            if image_errors:
                raise image_errors[0]
            if vision.pin_error:
                raise ValueError(vision.pin_error)
            if not _same_snapshot(before, Path(inputs.movie.source_path).stat()):
                raise ValueError("Source changed during Pass 2 boundary resolution")
            payload.update(database_editorial=qualification, qualification_run_id=run_id)
        except (OSError, ValueError, BoundaryFrameError, MediaSamplingError) as exc:
            error = f"{type(exc).__name__}: {exc}"
            _block_checkpoint(db, lease, block.block_id, "failed", {
                "error": error, "evidence": payload,
            })
            break
        _block_checkpoint(db, lease, block.block_id, "completed", payload)

    with _write_scope(db):
        _checkpoint(db, lease)
        workflow = _completed_workflow(db, run_id, plan)
        state = {"revision_id": revision_id}
        status = "interrupted"
        if workflow is not None:
            try:
                result = rebuild_qualified_result(db, revision_id, workflow)
            except ValueError as exc:
                error = str(exc)
            else:
                identity = _result_id(result)
                db.execute("INSERT INTO pass2_editorial_result VALUES (?,?,?,?)", (
                    identity, revision_id, result["decode_id"], canonical_json_bytes(result).decode(),
                ))
                state["result_id"] = identity
                status = "completed"
        if error is not None:
            state["error"] = error
        db.execute("UPDATE project_operation SET state_json=? WHERE operation_id=?",
                   (json.dumps(state), run_id))
        finish_operation(db, run_id, lease.worker_id, status, attempt_number=lease.attempt_number)
    return state
