"""Opt-in Pass 1 v3 evidence and completed-window projection."""

from __future__ import annotations

import logging
import re
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

from aeyes.analysis.pass1_artifacts_v3 import (
    Pass1V3WindowArtifact,
    pass1_v3_window_artifact_from_dict,
)
from aeyes.analysis.pass1_assessment_v3 import parse_pass1_assessment_response
from aeyes.analysis.pass1_v3_movie_manifest import read_pass1_v3_movie_window_plan
from aeyes.analysis.review import _decision_to_dict, load_review_decisions
from aeyes.analysis.review_v3 import load_review_session_v3
from aeyes.analysis.taxonomy import FindingCategory
from aeyes.video.d3d11va_occurrences import ffmpeg_build
from aeyes.video.sampler import (
    _fraction_to_decimal,
    movie_relative_timestamp,
    scheduled_source_timing,
)

from .database import _statements, connect_database, read_snapshot
from .dsa_parity import _evidence_file, _object
from .dsa_writer import qualify_native_occurrences
from .fingerprint import fingerprint_file
from .hashing import canonical_json_bytes, semantic_sha256
from .pass2_evidence import (
    _decode_pts,
    _read_decode,
    _stream,
    install_pass2_editorial_schema,
    verify_occurrence_source,
)
from .semantics import frame_set_hash
from .source import _same_snapshot, _write_scope, verify_registered_source
from .verification import LegacyResponseTarget, compare_legacy_response

_LOG = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pass1_v3_checkpoint (
    sequence INTEGER PRIMARY KEY,
    run_key TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    FOREIGN KEY(run_key) REFERENCES pass1_v3_run(run_key)
);
CREATE TABLE IF NOT EXISTS pass1_v3_run (
    run_key TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL REFERENCES video_stream(stream_id),
    legacy_run_id TEXT NOT NULL,
    plan_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pass1_v3_original (
    run_key TEXT NOT NULL REFERENCES pass1_v3_run(run_key),
    relative_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    payload BLOB NOT NULL CHECK(typeof(payload)='blob'),
    PRIMARY KEY(run_key, relative_path, sha256)
);
"""
_TABLES = ("pass1_v3_run", "pass1_v3_checkpoint", "pass1_v3_original")


def _install(db):
    for statement in _statements(_SCHEMA):
        db.execute(statement)
    for table in _TABLES:
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_{action.lower()}
                BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT,'Pass 1 v3 evidence is append-only'); END
            """)


def _id(kind, *values):
    return f"pass1-v3-{kind}:" + semantic_sha256(f"pass1-v3-{kind}:v1", values)


def _json(value):
    return canonical_json_bytes(value).decode("utf-8")


def pin_pass1_source(path, decoder, *, verified=None):
    """Capture the identity before acquiring frames for a new explicitly enabled run."""
    path = Path(path)
    if verified is None:
        before = path.stat()
        fingerprint = fingerprint_file(path, include_full_sha256=True)
    else:
        before, fingerprint = verified
    index, base, origin = scheduled_source_timing(path)
    pin = {
        "full_sha256": fingerprint.full_sha256,
        "stream_index": index,
        "time_base": [base.numerator, base.denominator],
        "origin": str(origin),
        "primary_video": True,
        "explicit_stream_selection": False,
    }
    if decoder == "d3d11va":
        pin["ffmpeg_build"] = ffmpeg_build()
    if not _same_snapshot(before, path.stat()):
        raise ValueError("Pass 1 source changed while capturing its identity")
    return pin


@dataclass(frozen=True)
class CompletedWindow:
    artifact: Pass1V3WindowArtifact
    attempt: dict
    response: list[dict]
    requested: dict[str, Fraction]


def _read_run(root):
    manifest_path = "run-manifest.json"
    evidence = {manifest_path: _evidence_file(root, manifest_path)}
    manifest = _object(evidence[manifest_path])
    current = read_pass1_v3_movie_window_plan(root / manifest_path)
    plans = {current.revision: current}
    for revision in manifest["configuration_revisions"]:
        number = revision["revision"]
        if number != current.revision:
            plans[number] = read_pass1_v3_movie_window_plan(root / manifest_path, revision=number)
    windows = {window["index"]: window for window in manifest["windows"]}
    attempts = {}
    for path in sorted((root / "attempts").glob("*.json")):
        match = re.fullmatch(r"window-(\d+)-attempt-(\d+)\.json", path.name)
        if match is None:
            continue
        index, ordinal = map(int, match.groups())
        relative = path.relative_to(root).as_posix()
        raw = evidence[relative] = _evidence_file(root, relative)
        value = _object(raw)
        window = windows[index]
        if (
            value["run_id"] != manifest["run_id"]
            or value["attempt"] != ordinal
            or value["window"]["index"] != index
            or Decimal(value["window"]["start_seconds"]) != Decimal(window["start_seconds"])
            or Decimal(value["window"]["end_seconds"]) != Decimal(window["end_seconds"])
            or (index, ordinal) in attempts
        ):
            raise ValueError("Pass 1 attempt identity differs from the window plan")
        attempts[index, ordinal] = value
    completed = []
    planned_windows = {
        index: (plan.plan.schedule, window)
        for plan in plans.values()
        for index, window in zip(plan.manifest_window_indices, plan.planned_windows, strict=True)
    }
    for index, window in windows.items():
        if window["status"] != "completed":
            continue
        relative = window["artifact"]
        raw = evidence[relative] = _evidence_file(root, relative)
        artifact = pass1_v3_window_artifact_from_dict(_object(raw))
        attempt = attempts[index, artifact.attempt_number]
        schedule, planned = planned_windows[index]
        indices = schedule.indices_in(planned.analysis_range)
        mapped = [frame["source_frame_index"] for frame in artifact.submitted_frames]
        if any(a >= b for a, b in pairwise(mapped)) or any(
            frame["source_frame_index"] not in indices
            or Decimal(frame["requested_timestamp"])
            != _fraction_to_decimal(schedule.timestamp_at(frame["source_frame_index"]))
            for frame in artifact.submitted_frames
        ):
            raise ValueError("Pass 1 submission differs from the explicit selection plan")
        if (
            artifact.run_id != manifest["run_id"]
            or artifact.window_index != index
            or _object(raw)["movie"] != manifest["movie"]
            or artifact.start_seconds != planned.analysis_range.start
            or artifact.end_seconds != planned.analysis_range.end
            or attempt["validation"]["status"] != "passed"
            or attempt["processing"]["model_id"] != artifact.processing.model_id
            or attempt["raw_response"] != artifact.raw_response
            or attempt["input_manifest"] != artifact.input_manifest
            or attempt["submitted_frames"] != list(artifact.submitted_frames)
        ):
            raise ValueError(
                "Pass 1 completed artifact differs from its plan or successful attempt"
            )
        labels = [
            frame["frame_id"] for frame in artifact.submitted_frames if frame["role"] == "target"
        ]
        response = _object(artifact.raw_response.encode())["frame_assessments"]
        parse_pass1_assessment_response(artifact.raw_response, labels)
        if response != [
            {key: item[key] for key in ("frame_id", "category_assessments")}
            for item in artifact.frame_assessments
        ]:
            raise ValueError("Pass 1 findings differ from the original response")
        requested = {
            frame["frame_id"]: schedule.timestamp_at(frame["source_frame_index"])
            for frame in artifact.submitted_frames
            if frame["role"] == "target"
        }
        completed.append(CompletedWindow(artifact, attempt, response, requested))
    relative = "review/decisions.json"
    if (root / relative).exists():
        evidence[relative] = _evidence_file(root, relative)
    review = load_review_decisions(load_review_session_v3(root, manifest=manifest))
    if relative in evidence and _object(evidence[relative])["decisions"] != {
        key: _decision_to_dict(value) for key, value in review.items()
    }:
        raise ValueError("Pass 1 review changed during comparison")
    return manifest, evidence, completed, review


def _source(db, manifest):
    pin = manifest["configuration"].get("project_source_pin")
    if not pin:
        raise ValueError("Pass 1 database writes require a newly opted-in run")
    candidates = db.execute(
        """
        SELECT s.stream_id FROM video_stream s
        JOIN source_media_revision r USING(source_revision_id)
        WHERE r.full_sha256=? AND r.verification_status='verified' AND s.stream_index=?
    """,
        (pin["full_sha256"], pin["stream_index"]),
    ).fetchall()
    if len(candidates) != 1:
        raise ValueError("Pass 1 requires one matching fully verified registered source stream")
    stream = _stream(db, candidates[0][0])
    base = Fraction(stream["time_base_num"], stream["time_base_den"])
    if pin["time_base"] != [base.numerator, base.denominator]:
        raise ValueError("Pass 1 registered time base differs from the saved plan")
    key = _id(
        "run",
        stream["stream_id"],
        manifest["run_id"],
        manifest["configuration"]["project_run_token"],
    )
    return stream, base, key


def _qualified_ticks(db, stream, manifest, before, path, *, pinned_id=None):
    config = manifest["configuration"]
    pin = config["project_source_pin"]
    decoder = config["decoder"]
    if "native_image_encoding" in config:
        path, verified, fingerprint = verify_registered_source(db, stream, path, establish=True)
    else:
        path, verified, fingerprint = verify_occurrence_source(stream, path, require_full=True)
    if pin_pass1_source(path, decoder, verified=(verified, fingerprint)) != pin:
        raise ValueError("Pass 1 source or decoder differs from the acquisition pin")
    index_decoder = config.get("occurrence_decoder", decoder)
    qualification = dict(pin)
    if index_decoder != decoder:
        qualification["ffmpeg_build"] = config["occurrence_ffmpeg_build"]
    decode_id = qualify_native_occurrences(
        db, stream, path, verified, index_decoder, qualification, pinned_id=pinned_id,
    )
    source_stream, evidence = _read_decode(db, decode_id)
    if (
        source_stream != stream["stream_id"]
        or evidence["source_full_sha256"] != pin["full_sha256"]
        or evidence["time_base"] != pin["time_base"]
        or (index_decoder == "d3d11va" and evidence["census"]["status"] != "compatible")
        or not _same_snapshot(before, path.stat())
    ):
        raise ValueError("Pass 1 occurrence evidence is incompatible with the acquisition")
    return decode_id, _decode_pts(evidence)


def _taxonomy(attempt):
    system = attempt["submission"]["system_prompt"]
    delimiter = "CLASSIFICATION TAXONOMY\n"
    if delimiter not in system:
        raise ValueError("Pass 1 attempt does not include the exact taxonomy definitions")
    categories = [category.value for category in FindingCategory]
    definition = {"system_prompt": system, "categories": categories}
    return _id("taxonomy", definition), definition, categories


def _window_ids(key, artifact):
    scan = _id("scan", key, artifact.window_index)
    return scan, _id("model", scan), _id("invocation", scan, artifact.attempt_number)


def _project_window(db, key, stream, base, manifest, window, decode_id, ticks):
    artifact, attempt, response = window.artifact, window.attempt, window.response
    owner, source, stream_id = (
        stream[k] for k in ("project_id", "source_revision_id", "stream_id")
    )
    scan, run, invocation = _window_ids(key, artifact)
    if db.execute("SELECT 1 FROM model_run WHERE model_run_id=?", (run,)).fetchone():
        _compare_window(db, key, stream, base, window)
        return
    taxonomy, definition, categories = _taxonomy(attempt)
    targets = [frame for frame in artifact.submitted_frames if frame["role"] == "target"]
    origin = Decimal(manifest["configuration"]["project_source_pin"]["origin"])
    ambiguous = {
        pts
        for (pts,) in db.execute(
            "SELECT pts FROM pass2_ambiguous_pts WHERE stream_id=?", (stream_id,)
        )
    }
    if len({frame["pts"] for frame in targets}) != len(targets) or any(
        ticks[frame["pts"]] != 1
        or frame["pts"] in ambiguous
        or Fraction(frame["time_base_numerator"], frame["time_base_denominator"]) != base
        or Decimal(frame["actual_timestamp"])
        != movie_relative_timestamp(frame["pts"], base, origin)
        for frame in artifact.submitted_frames
    ):
        raise ValueError(f"Pass 1 window {artifact.window_index} has unsupported frame identity")
    frame_set = _id("frames", scan)
    profile = _id("profile", key, taxonomy)
    revision = _id("profile-revision", profile)
    category_ids = {name: _id("category", taxonomy, name) for name in categories}
    if (
        db.execute(
            "SELECT 1 FROM taxonomy_revision WHERE taxonomy_revision_id=?", (taxonomy,)
        ).fetchone()
        is None
    ):
        db.execute("INSERT INTO taxonomy(taxonomy_id,name) VALUES (?,'Pass 1 v3')", (taxonomy,))
        db.execute(
            "INSERT INTO taxonomy_revision VALUES (?,?,1,?)",
            (taxonomy, taxonomy, _json(definition)),
        )
        db.executemany(
            "INSERT INTO taxonomy_category VALUES (?,?,?)",
            ((value, taxonomy, name) for name, value in category_ids.items()),
        )
    if (
        db.execute("SELECT 1 FROM pass1_scan_profile WHERE profile_id=?", (profile,)).fetchone()
        is None
    ):
        db.execute("INSERT INTO pass1_scan_profile VALUES (?,?,'Pass 1 v3')", (profile, owner))
        db.execute(
            "INSERT INTO pass1_scan_profile_revision VALUES (?,?,1,?,?)",
            (revision, profile, taxonomy, _json(manifest["configuration"])),
        )
    db.execute(
        """
        INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose)
        VALUES (?,?,?,'pass1_window_input')
    """,
        (frame_set, owner, source),
    )
    members = []
    context = []
    for ordinal, frame in enumerate(targets):
        pts = frame["pts"]
        prior = db.execute(
            "SELECT frame_id FROM canonical_frame WHERE stream_id=? AND pts=?", (stream_id, pts)
        ).fetchone()
        frame_id = prior[0] if prior else _id("frame", stream_id, pts)
        if not prior:
            db.execute(
                "INSERT INTO canonical_frame VALUES (?,?,?,?,?)",
                (frame_id, owner, source, stream_id, pts),
            )
        acquisition = _id("acquisition", invocation, frame["frame_id"])
        requested = window.requested[frame["frame_id"]]
        normalization = {"decode_id": decode_id, **frame}
        if encoding := manifest["configuration"].get("native_image_encoding"):
            normalization["pass1_native_image"] = {
                **encoding, "start": str(artifact.start_seconds), "end": str(artifact.end_seconds),
            }
        db.execute(
            """
            INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,
                requested_time_num,requested_time_den,actual_pts,decoder,normalization_json,status)
            VALUES (?,?,?,?,?,?,?,?,'acquired')
        """,
            (
                acquisition,
                frame_id,
                source,
                requested.numerator,
                requested.denominator,
                pts,
                manifest["configuration"]["decoder"],
                _json(normalization),
            ),
        )
        db.execute("INSERT INTO frame_set_member VALUES (?,?,?)", (frame_set, ordinal, frame_id))
        members.append({"ordinal": ordinal, "stream_id": stream_id, "pts": pts})
        context.append((frame_id, acquisition))
    db.execute(
        """
        UPDATE frame_set SET status='sealed',member_count=?,semantic_hash=? WHERE frame_set_id=?
    """,
        (len(members), frame_set_hash(owner, source, "pass1_window_input", members), frame_set),
    )
    db.execute(
        """
        INSERT INTO pass1_scan(pass1_scan_id,project_id,source_revision_id,profile_revision_id,input_frame_set_id)
        VALUES (?,?,?,?,?)
    """,
        (scan, owner, source, revision, frame_set),
    )
    db.execute(
        """
        INSERT INTO model_run(model_run_id,project_id,source_revision_id,workflow_type,input_frame_set_id,
                              pass1_scan_id,profile_revision_id,model_name,configuration_json)
        VALUES (?,?,?,'pass1',?,?,?,?,?)
    """,
        (
            run,
            owner,
            source,
            frame_set,
            scan,
            revision,
            artifact.processing.model_id,
            _json({"legacy_run_key": key, "window_index": artifact.window_index}),
        ),
    )
    db.execute("UPDATE model_run SET status='running' WHERE model_run_id=?", (run,))
    db.execute(
        """
        INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status,request_json)
        VALUES (?,?,?,'submitted',?)
    """,
        (invocation, run, artifact.attempt_number, _json(attempt)),
    )
    assessments = []
    for item, (frame_id, acquisition) in zip(response, context, strict=True):
        binding = _id("invocation-frame", invocation, frame_id)
        db.execute(
            "INSERT INTO invocation_frame VALUES (?,?,?,?,'assessed')",
            (binding, invocation, frame_id, acquisition),
        )
        for finding in item["category_assessments"]:
            category = category_ids[finding["category"]]
            db.execute(
                """
                INSERT INTO model_assessment(assessment_id,invocation_frame_id,assessment_type,
                                             category_id,description,raw_json)
                VALUES (?,?,'pass1',?,?,?)
            """,
                (
                    _id("finding", binding, category),
                    binding,
                    category,
                    finding["reason"],
                    _json(finding),
                ),
            )
        assessments.append({**item, "frame_id": frame_id})
    db.execute(
        "UPDATE model_invocation SET status='completed',response_text=? WHERE invocation_id=?",
        (_json({"frame_assessments": assessments}), invocation),
    )
    db.executemany(
        """
        INSERT INTO run_frame_coverage VALUES (?,?,?,?,'completed')
    """,
        (
            (_id("coverage", run, frame), run, frame, _id("invocation-frame", invocation, frame))
            for frame, _ in context
        ),
    )
    db.execute(
        """
        UPDATE model_run SET status='completed',completed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE model_run_id=?
    """,
        (run,),
    )
    _compare_window(db, key, stream, base, window)


def _compare_window(db, key, stream, base, window):
    artifact, attempt = window.artifact, window.attempt
    scan, run, invocation = _window_ids(key, artifact)
    taxonomy, definition, _ = _taxonomy(attempt)
    if not db.execute(
        """
        SELECT 1 FROM model_run r JOIN pass1_scan_profile_revision p USING(profile_revision_id)
        JOIN taxonomy_revision t USING(taxonomy_revision_id)
        JOIN model_invocation i USING(model_run_id)
        WHERE r.model_run_id=? AND r.status='completed' AND r.pass1_scan_id=?
        AND r.model_name=? AND i.invocation_id=? AND i.request_json=?
        AND t.taxonomy_revision_id=? AND t.definition_json=?
    """,
        (
            run,
            scan,
            artifact.processing.model_id,
            invocation,
            _json(attempt),
            taxonomy,
            _json(definition),
        ),
    ).fetchone():
        raise ValueError(
            f"Pass 1 model, prompt or taxonomy differs for window {artifact.window_index}"
        )
    targets = [
        LegacyResponseTarget(
            frame["frame_id"],
            _id("acquisition", invocation, frame["frame_id"]),
            frame["pts"],
            base,
            window.requested[frame["frame_id"]],
        )
        for frame in artifact.submitted_frames
        if frame["role"] == "target"
    ]
    compare_legacy_response(
        db,
        invocation,
        source_revision_id=stream["source_revision_id"],
        stream_id=stream["stream_id"],
        response_text=artifact.raw_response,
        targets=targets,
    )
    for target, assessment in zip(targets, artifact.frame_assessments, strict=True):
        findings = db.execute(
            """
            SELECT a.raw_json,a.description FROM invocation_frame f
            JOIN run_frame_coverage c USING(invocation_frame_id)
            LEFT JOIN model_assessment a USING(invocation_frame_id)
            WHERE f.invocation_id=? AND f.acquisition_id=? AND c.model_run_id=? AND c.status='completed'
        """,
            (invocation, target.acquisition_id, run),
        ).fetchall()
        expected = [(_json(item), item["reason"]) for item in assessment["category_assessments"]]
        if sorted(map(tuple, findings)) != sorted(expected or [(None, None)]):
            raise ValueError("Pass 1 findings or assessed coverage differ")


def _review_bindings(db, key, completed):
    for window in completed:
        artifact, attempt, response = window.artifact, window.attempt, window.response
        _, _, invocation = _window_ids(key, artifact)
        taxonomy, _, _ = _taxonomy(attempt)
        for item in response:
            if not item["category_assessments"]:
                continue
            acquisition = _id("acquisition", invocation, item["frame_id"])
            ((frame,),) = db.execute(
                "SELECT frame_id FROM invocation_frame WHERE invocation_id=? AND acquisition_id=?",
                (invocation, acquisition),
            ).fetchall()
            for finding in item["category_assessments"]:
                name = finding["category"]
                observation = f"v3:{artifact.window_index}:{item['frame_id']}:{name}"
                scope = _id("review", key, observation)
                category = _id("category", taxonomy, name)
                yield observation, frame, scope, taxonomy, category


def _mirror_review(db, key, completed, review, *, persist):
    for observation, frame, scope, taxonomy, category in _review_bindings(db, key, completed):
        (head,) = db.execute(
            """
            SELECT h.human_assessment_id,h.decision,h.notes FROM human_assessment h
            WHERE h.frame_id=? AND h.review_scope_id=? AND NOT EXISTS (
                SELECT 1 FROM human_assessment next
                WHERE next.supersedes_assessment_id=h.human_assessment_id
            )
        """,
            (frame, scope),
        ).fetchall() or [(None, None, None)]
        decision = review.get(observation)
        wanted = (
            (decision.outcome.value, _json(_decision_to_dict(decision)))
            if decision
            else ("WITHDRAW", None)
        )
        if tuple(head[1:]) == wanted or (decision is None and head[0] is None):
            continue
        if not persist:
            raise ValueError(f"Pass 1 review differs for observation {observation}")
        if head[0] is None:
            db.execute(
                """
                INSERT INTO review_scope(review_scope_id,scope_type,taxonomy_revision_id,category_id,definition_hash)
                VALUES (?,'taxonomy',?,?,?)
            """,
                (scope, taxonomy, category, scope.split(":", 1)[1]),
            )
        db.execute(
            """
            INSERT INTO human_assessment(human_assessment_id,frame_id,review_scope_id,decision,notes,supersedes_assessment_id)
            VALUES (?,?,?,?,?,?)
        """,
            (_id("review-event", scope, head[0], wanted), frame, scope, *wanted, head[0]),
        )


def _snapshot_files(evidence):
    return {name: sha256(raw).hexdigest() for name, raw in evidence.items()}


def _latest_checkpoint(db, key):
    row = db.execute(
        """
        SELECT evidence_json FROM pass1_v3_checkpoint WHERE run_key=? ORDER BY sequence DESC LIMIT 1
    """,
        (key,),
    ).fetchone()
    return row[0] if row else None


@read_snapshot
def compare_pass1_v3(db, run_directory):
    """Read-only parity including exact legacy bytes, native coverage, and independent review heads."""
    root = Path(run_directory).resolve(strict=True)
    manifest, evidence, completed, review = _read_run(root)
    stream, base, key = _source(db, manifest)
    report = {
        "run_id": manifest["run_id"],
        "run_key": key,
        "legacy_status": manifest["status"],
        "completed_windows": len(completed),
        "window_statuses": dict(Counter(window["status"] for window in manifest["windows"])),
        "reviewed_observations": len(review),
    }
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='pass1_v3_checkpoint'").fetchone():
        return {**report, "status": "unprojected"}
    latest = _latest_checkpoint(db, key)
    if latest is None:
        return {**report, "status": "unprojected"}
    if latest != _json(_snapshot_files(evidence)):
        raise ValueError("Pass 1 legacy files differ from the latest database checkpoint")
    for name, digest in _object(latest.encode()).items():
        row = db.execute(
            """
            SELECT payload FROM pass1_v3_original WHERE run_key=? AND relative_path=? AND sha256=?
        """,
            (key, name, digest),
        ).fetchone()
        if row is None or row[0] != evidence[name]:
            raise ValueError(f"Pass 1 retained evidence differs: {name}")
    for window in completed:
        _compare_window(db, key, stream, base, window)
    _mirror_review(db, key, completed, review, persist=False)
    if _snapshot_files(_read_run(root)[1]) != _snapshot_files(evidence):
        raise ValueError("Pass 1 legacy files changed during comparison")
    return {**report, "status": "matched"}


def persist_pass1_v3(db, run_directory):
    """Append checked evidence and project completed windows inside one transaction."""
    root = Path(run_directory).resolve(strict=True)
    manifest, evidence, completed, review = _read_run(root)
    stream, base, key = _source(db, manifest)
    path = Path(manifest["movie"]["source_path"])
    needs_occurrences = any(
        not db.execute(
            "SELECT 1 FROM model_run WHERE model_run_id=?", (_window_ids(key, window.artifact)[1],)
        ).fetchone()
        for window in completed
    )
    snapshot = _json(_snapshot_files(evidence))
    before = decode_id = ticks = None
    if needs_occurrences:
        before = path.stat()
        # Keep full-source qualification outside the projection transaction.
        install_pass2_editorial_schema(db)
        decode_id, pts = _qualified_ticks(db, stream, manifest, before, path)
        ticks = Counter(pts)
    with _write_scope(db):
        _install(db)
        plan = _json(manifest["configuration_revisions"][0]["configuration"])
        db.execute(
            "INSERT INTO pass1_v3_run VALUES (?,?,?,?) ON CONFLICT(run_key) DO NOTHING",
            (key, stream["stream_id"], manifest["run_id"], plan),
        )
        if not db.execute(
            "SELECT 1 FROM pass1_v3_run WHERE run_key=? AND plan_json=?", (key, plan)
        ).fetchone():
            raise ValueError("Pass 1 run identity already belongs to another plan")
        latest = _latest_checkpoint(db, key)
        if latest != snapshot:
            for name, raw in evidence.items():
                digest = sha256(raw).hexdigest()
                db.execute(
                    """
                    INSERT INTO pass1_v3_original VALUES (?,?,?,?) ON CONFLICT DO NOTHING
                """,
                    (key, name, digest, raw),
                )
            db.execute(
                "INSERT INTO pass1_v3_checkpoint(run_key,evidence_json) VALUES (?,?)",
                (key, snapshot),
            )
        for window in completed:
            _project_window(db, key, stream, base, manifest, window, decode_id, ticks)
        _mirror_review(db, key, completed, review, persist=True)
        if before is not None and not _same_snapshot(before, path.stat()):
            raise ValueError("Pass 1 source changed during persistence")
        return compare_pass1_v3(db, root)


def checkpoint_pass1_v3(database, run_directory):
    """Report secondary persistence failures while leaving the legacy result available."""
    try:
        with closing(connect_database(Path(database).expanduser().resolve(strict=True))) as db:
            return persist_pass1_v3(db, run_directory)
    except Exception as exc:  # noqa: BLE001 - the opt-in projection cannot fail the legacy workflow.
        _LOG.warning("Pass 1 database projection incomplete (%s): %s", database, exc)
        return None
