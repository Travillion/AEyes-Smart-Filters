"""Opt-in comparison of a completed DSA run against a disposable project projection."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from aeyes.analysis.directed_review import (
    effective_classification,
    load_directed_review_session_from_archive,
    parse_archive_human_decisions,
)
from aeyes.analysis.directed_scene import DIRECTED_PROMPT_VERSION, _build_prompt, _movie_fingerprint
from aeyes.video.sampler import (
    _fraction_to_decimal,
    movie_relative_timestamp,
    scheduled_source_timing,
)
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange

from .database import read_snapshot
from .dsa_evidence import latest_original, verify_original
from .fingerprint import fingerprint_file
from .hashing import semantic_sha256, unique_object
from .pass2_evidence import _decode_pts, _read_decode, _stream, check_pass2_editorial_schema
from .source import _same_snapshot
from .verification import LegacyResponseTarget, _rows, compare_legacy_response


@dataclass(frozen=True, slots=True)
class DsaFrameParity:
    frame_id: str
    legacy_key: str
    model_classification: str
    review_event_id: str | None
    review_decision: str | None
    effective_classification: str


@dataclass(frozen=True, slots=True)
class DsaRunParity:
    source_revision_id: str
    target_revision_id: str
    review_scope_id: str
    model_run_id: str
    frames: tuple[DsaFrameParity, ...]
    # Capture the original evidence, including whitespace and legacy IDs.
    evidence: tuple[tuple[str, bytes], ...]


def dsa_scene_scope_id(
    source_revision_id: str, stream_id: str, target_revision_id: str, archive_manifest: bytes
) -> str:
    """Pin a review scope to a registered source, exact target and one archive."""
    digest = semantic_sha256(
        "dsa-scene-scope:v1",
        [
            source_revision_id,
            stream_id,
            target_revision_id,
            sha256(archive_manifest).hexdigest(),
        ],
    )
    return f"dsa-scene-v1:{digest}"


def dsa_review_conflicts(scenes: Sequence[DsaRunParity]) -> dict[tuple[str, str], tuple[str, ...]]:
    """Report opposing active human decisions for the same frame and exact target."""
    if len({scene.source_revision_id for scene in scenes}) > 1:
        raise ValueError("conflict comparison requires one source revision")
    reviews = defaultdict(dict)
    for scene in scenes:
        for frame in scene.frames:
            key = scene.target_revision_id, frame.frame_id
            by_scope = reviews[key]
            previous = by_scope.setdefault(
                scene.review_scope_id, (frame.review_event_id, frame.review_decision)
            )
            if previous != (frame.review_event_id, frame.review_decision):
                raise ValueError("conflict comparison requires one review state per scene")
    return {
        key: tuple(
            sorted(
                scope for scope, (_, decision) in by_scope.items() if decision in {"FLAG", "CLEAR"}
            )
        )
        for key, by_scope in reviews.items()
        if {decision for _, decision in by_scope.values()} >= {"FLAG", "CLEAR"}
    }


def _evidence_file(root, relative):
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"DSA evidence path is outside its directory: {relative}")
    return path.read_bytes()


def _object(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise TypeError("DSA evidence must be a JSON object")
    return value


def dsa_schedule(archive):
    sampling = archive["sampling"]
    rate = int(sampling["sampling_rate"].removesuffix("fps"))
    bounds = sampling["time_range"]
    return UniformFpsPolicy(rate).build_schedule(
        TimeRange(Decimal(bounds["start_seconds"]), Decimal(bounds["end_seconds"]))
    )


def _check_source(db, stream_id, decode_id, source_path, archive, *, verified=None,
                  registered_source=False):
    if not check_pass2_editorial_schema(db):
        raise ValueError("DSA comparison requires an existing sequential decode observation")
    stream = _stream(db, stream_id)
    observed_stream, observation = _read_decode(db, decode_id)
    if verified is None:
        before = source_path.stat()
        fingerprint = fingerprint_file(source_path, include_full_sha256=True)
    else:
        before, fingerprint = verified
    movie = archive["movie"]
    if (
        stream["verification_status"] != "verified"
        or fingerprint.full_sha256 != stream["full_sha256"]
        or fingerprint.sampled_sha256 != stream["sampled_fingerprint"]
        or fingerprint.algorithm != stream["fingerprint_algorithm"]
        or fingerprint.file_size != stream["file_size"]
        or (not registered_source and movie["file_size_bytes"] != stream["file_size"])
        or (not registered_source and movie["fingerprint"] != _movie_fingerprint(source_path))
        or not _same_snapshot(before, source_path.stat())
    ):
        raise ValueError("DSA source does not match the registered revision and archive")
    base = Fraction(stream["time_base_num"], stream["time_base_den"])
    qualification = archive.get("database_sampling")
    if qualification is None:
        origin = Decimal(0)
        compatible = stream["stream_index"] == 0 and observation["stream_start"] == 0 and (
            db.execute(
                "SELECT count(*) FROM video_stream WHERE source_revision_id=?",
                (stream["source_revision_id"],),
            ).fetchone()[0] == 1
        )
    else:
        index, sampled_base, origin = scheduled_source_timing(
            source_path, qualification["stream_index"]
            if qualification["explicit_stream_selection"] else None,
        )
        compatible = (
            type(qualification["stream_index"]) is int
            and index == qualification["stream_index"] == stream["stream_index"]
            and sampled_base == base
            and qualification["time_base"] == [base.numerator, base.denominator]
            and Decimal(qualification["movie_timeline_origin_seconds"]) == origin
        )
    decoder = archive["sampling"]["decoder"]
    decoder_matches = decoder == "software" and observation["decoder"] == "pyav-software"
    hardware_index = archive.get("occurrence_decoder", decoder) == "d3d11va"
    if hardware_index and qualification:
        census = observation.get("census", {})
        decoder_matches = (
            observation["decoder"] == "ffmpeg-d3d11va"
            and census.get("schema_version") == 2
            and census.get("status") == "compatible"
            and census.get("ffmpeg_build") == archive.get("occurrence_ffmpeg_build", qualification.get("ffmpeg_build"))
            and census.get("stream_index") == stream["stream_index"]
            and census.get("time_base") == observation["time_base"]
            and qualification.get("primary_video") is True
            and qualification.get("explicit_stream_selection") is False
        )
    if (
        not compatible
        or observed_stream != stream_id
        or observation["source_full_sha256"] != fingerprint.full_sha256
        or observation["source_sampled_sha256"] != fingerprint.sampled_sha256
        or observation["time_base"] != [base.numerator, base.denominator]
        or not decoder_matches
    ):
        raise ValueError("DSA acquisition stream, timeline or decoder differs from its qualification")
    if qualification and any(
        Decimal(frame["requested_timestamp"]) != _fraction_to_decimal(target)
        for frame, target in zip(archive["frames"], dsa_schedule(archive).targets, strict=True)
    ):
        raise ValueError("DSA archive requests differ from the sampling schedule")
    observed = Counter(_decode_pts(observation))
    if hardware_index and decoder == "software":
        from .pass2_evidence import require_census_selection

        for target, frame in zip(dsa_schedule(archive).targets, archive["frames"], strict=True):
            require_census_selection(observation["pts"], base, origin, target, frame["pts"])
    requested_pts = [frame["pts"] for frame in archive["frames"]]
    ambiguous = {
        pts
        for (pts,) in db.execute(
            "SELECT pts FROM pass2_ambiguous_pts WHERE stream_id=?", (stream_id,)
        )
    }
    if (
        len(set(requested_pts)) != len(requested_pts)
        or any(observed[pts] != 1 for pts in requested_pts)
        or ambiguous.intersection(requested_pts)
    ):
        raise ValueError("DSA frame PTS is missing, repeated or ambiguous")
    return stream, base, origin


def _review_heads(db, scope_id, target_revision_id, frame_ids):
    scopes = _rows(db, "SELECT * FROM review_scope WHERE review_scope_id=?", (scope_id,))
    if (
        len(scopes) != 1
        or scopes[0]["scope_type"] != "dsa_target"
        or scopes[0]["target_revision_id"] != target_revision_id
        or scopes[0]["definition_hash"] != scope_id.removeprefix("dsa-scene-v1:")
    ):
        raise ValueError("DSA comparison requires the exact archive review scope")
    rows = _rows(
        db,
        """
        SELECT frame_id, decision, human_assessment_id, supersedes_assessment_id, created_at
        FROM human_assessment WHERE review_scope_id=?
    """,
        (scope_id,),
    )
    by_id = {row["human_assessment_id"]: row for row in rows}
    successors = {}
    roots = {}
    for row in rows:
        frame, decision, event, parent = (row[key] for key in (
            "frame_id", "decision", "human_assessment_id", "supersedes_assessment_id",
        ))
        if frame not in frame_ids or decision not in {"FLAG", "CLEAR", "WITHDRAW"}:
            raise ValueError("invalid DSA scene review event")
        if parent is None:
            if frame in roots or decision == "WITHDRAW":
                raise ValueError("invalid DSA scene review root")
            roots[frame] = row
        else:
            prior = by_id.get(parent)
            if (
                prior is None
                or prior["frame_id"] != frame
                or parent in successors
                or (decision == "WITHDRAW" and prior["decision"] == "WITHDRAW")
            ):
                raise ValueError("invalid DSA scene review predecessor")
            successors[parent] = row
    heads = {}
    visited = set()
    for frame, row in roots.items():
        while row is not None:
            event = row["human_assessment_id"]
            if event in visited:
                raise ValueError("cyclic DSA scene review history")
            visited.add(event)
            heads[frame] = row
            row = successors.get(event)
    if len(visited) != len(rows):
        raise ValueError("disconnected DSA scene review history")
    return heads


def _compare_attempts(
    db, run, run_id, run_root, session, archive, stream_id, base, origin, source_id, writer
):
    decoder = archive["sampling"]["decoder"]
    schedule = dsa_schedule(archive).targets if writer else ()
    invocation_rows = _rows(
        db,
        """
        SELECT * FROM model_invocation WHERE model_run_id=?
    """,
        (run_id,),
    )
    invocations = {}
    for row in invocation_rows:
        metadata = _object(row["request_json"].encode())
        key = tuple(
            metadata[field] for field in ("batch_index", "session_number", "attempt_number")
        )
        if key in invocations:
            raise ValueError("ambiguous DSA attempt attribution")
        invocations[key] = row, metadata
    evidence = []
    covered = []
    sessions = {session["session_number"] for session in run["sessions"]}
    batch_size = session.batch_size
    offsets = range(0, len(session.frames), batch_size)
    for index, (batch, offset) in enumerate(zip(run["batch_results"], offsets, strict=True)):
        frames = session.frames[offset : offset + batch_size]
        originals = archive["frames"][offset : offset + batch_size]
        requests = schedule[offset : offset + batch_size] if writer else [
            Fraction(frame["requested_timestamp"]) for frame in originals
        ]
        labels = [frame.frame_id for frame in frames]
        system, user = _build_prompt(archive["scene"], originals)
        if (
            batch["batch_index"] != index
            or batch["frame_ids"] != labels
            or batch["status"] != "completed"
            or any(f.batch_index != index for f in frames)
        ):
            raise ValueError("DSA batch membership or status differs")
        successes = []
        previous_attempt = 0
        previous_session = 0
        for summary in batch["attempts"]:
            attempt = summary["attempt_number"]
            session_number = summary["session_number"]
            key = index, session_number, attempt
            relative = f"responses/batch-{index + 1:04d}-attempt-{attempt:04d}.json"
            if (
                key not in invocations
                or summary["artifact"] != relative
                or attempt <= previous_attempt
                or session_number < previous_session
                or session_number not in sessions
            ):
                raise ValueError("DSA attempt has no exact invocation binding")
            previous_attempt, previous_session = attempt, session_number
            row, metadata = invocations.pop(key)
            raw = _evidence_file(run_root, relative)
            record = _object(raw)
            if (
                metadata["legacy_artifact_sha256"] != sha256(raw).hexdigest()
                or tuple(
                    record[field] for field in ("batch_index", "session_number", "attempt_number")
                )
                != key
                or record["frame_ids"] != labels
                or record["system_prompt"] != system
                or record["user_prompt"] != user
                or record["expected_assessment_count"] != len(labels)
                or record["response_received"] is not summary["response_received"]
            ):
                raise ValueError("DSA attempt artifact or submission differs")
            if writer:
                verify_original(db, run_id, "attempt", relative, raw)
                if record["submitted_image_sha256"] != [f["image_sha256"] for f in originals]:
                    raise ValueError("DSA submitted JPEG hashes differ from the archive")
                if not _submission_matches(
                    db, row["invocation_id"], originals, requests, stream_id, decoder
                ):
                    raise ValueError("DSA recorded submission slots differ from the archive")
            evidence.append((relative, raw))
            response = record.get("raw_response_content")
            if summary["status"] == "completed":
                if row["status"] != "completed" or record["validation_status"] != "passed":
                    raise ValueError("DSA successful attempt status differs")
                successes.append(attempt)
                covered.extend(
                    _compare_completed_batch(
                        db,
                        row["invocation_id"],
                        run_id,
                        source_id,
                        stream_id,
                        base,
                        origin,
                        response,
                        frames,
                        originals,
                        requests,
                        decoder,
                    )
                )
            else:
                expected = {"request": "execution_failed", "validation": "invalid"}.get(
                    summary["failure_kind"]
                )
                if (
                    summary["status"] != "failed"
                    or record["validation_status"] != "failed"
                    or expected is None
                    or row["status"] != expected
                    or record["failure_kind"] != summary["failure_kind"]
                    or row["response_text"] != response
                    or (writer and row["error_text"] != record["error"])
                ):
                    raise ValueError("DSA failed attempt evidence differs")
        if (
            successes != [batch["successful_attempt_number"]]
            or batch["attempts"][-1]["status"] != "completed"
            or batch["artifact"] != batch["attempts"][-1]["artifact"]
        ):
            raise ValueError("DSA batch requires exactly one terminal successful attempt")
    attempt_paths = {path for path, _ in evidence}
    file_paths = {
        path.relative_to(run_root).as_posix()
        for path in (run_root / "responses").glob("batch-*.json")
    }
    if writer:
        uncommitted = {
            row[0] for row in db.execute(
                "SELECT name FROM dsa_original_evidence WHERE owner_id=? AND kind='uncommitted'",
                (run_id,),
            )
        }
        if uncommitted != file_paths - attempt_paths:
            raise ValueError("DSA uncommitted attempt files differ from the retained evidence")
        for relative in sorted(uncommitted):
            raw = _evidence_file(run_root, relative)
            verify_original(db, run_id, "uncommitted", relative, raw)
            evidence.append((relative, raw))
        file_paths -= uncommitted
    if invocations or attempt_paths != file_paths:
        raise ValueError("unattributed attempts exist for the selected DSA run")
    return covered, evidence


def _submission_matches(db, invocation, originals, requests, stream_id, decoder):
    rows = db.execute(
        """
        SELECT f.stream_id,f.pts,a.requested_time_num,a.requested_time_den,a.actual_pts,a.decoder,
               image.sha256
        FROM invocation_frame i JOIN canonical_frame f USING(frame_id)
        JOIN frame_acquisition a USING(acquisition_id) JOIN artifact image USING(artifact_id)
        JOIN model_invocation v USING(invocation_id) JOIN model_run r USING(model_run_id)
        JOIN frame_set_member m ON m.frame_id=f.frame_id AND m.frame_set_id=r.input_frame_set_id
        WHERE i.invocation_id=? ORDER BY m.ordinal
        """, (invocation,)
    ).fetchall()
    expected = []
    for frame, requested in zip(originals, requests, strict=True):
        expected.append((stream_id, frame["pts"], requested.numerator, requested.denominator,
                         frame["pts"], decoder, frame["image_sha256"]))
    return list(map(tuple, rows)) == expected


def _compare_completed_batch(
    db, invocation, run_id, source_id, stream_id, base, origin, response, frames, originals, requests, decoder
):
    rows = _rows(
        db,
        """
        SELECT f.frame_id, f.acquisition_id, a.decoder, image.sha256, image.byte_length,
               coverage.status AS coverage_status, ma.visible
        FROM invocation_frame f
        JOIN model_run r ON r.model_run_id=?
        JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id AND m.frame_id=f.frame_id
        JOIN frame_acquisition a USING(acquisition_id)
        LEFT JOIN artifact image ON image.artifact_id=a.artifact_id
        JOIN model_assessment ma USING(invocation_frame_id)
        LEFT JOIN run_frame_coverage coverage
            ON coverage.model_run_id=r.model_run_id
               AND coverage.invocation_frame_id=f.invocation_frame_id
               AND coverage.frame_id=f.frame_id
        WHERE f.invocation_id=? ORDER BY m.ordinal
    """,
        (run_id, invocation),
    )
    targets = []
    for row, frame, original, requested in zip(rows, frames, originals, requests, strict=True):
        image = frame.image_path.read_bytes()
        if (
            row["coverage_status"] != "completed"
            or row["decoder"] != decoder
            or row["sha256"] != original.get("image_sha256")
            or row["sha256"] != sha256(image).hexdigest()
            or row["byte_length"] != len(image)
            or Fraction(frame.time_base_numerator, frame.time_base_denominator) != base
            or frame.actual_timestamp != movie_relative_timestamp(frame.pts, base, origin)
            or frame.model_classification != ("flagged" if row["visible"] else "cleared")
        ):
            raise ValueError("DSA frame acquisition or completed model coverage differs")
        targets.append(
            LegacyResponseTarget(
                frame.frame_id,
                row["acquisition_id"],
                frame.pts,
                base,
                requested,
            )
        )
    if not isinstance(response, str):
        raise TypeError("DSA successful attempt requires exact response content")
    compare_legacy_response(
        db,
        invocation,
        source_revision_id=source_id,
        stream_id=stream_id,
        response_text=response,
        targets=targets,
    )
    for parsed, frame in zip(_object(response.encode())["frame_assessments"], frames, strict=True):
        if parsed["reason"] != frame.reason:
            raise ValueError("DSA response reason differs from the selected run manifest")
    return [row["frame_id"] for row in rows]


@read_snapshot
def select_dsa_writer_run(db, archive_raw, legacy_run_id):
    """Resolve a legacy run only within its exact registered archive."""
    rows = db.execute(
        """
        SELECT model_run_id,status,configuration_json FROM model_run
        WHERE workflow_type='dsa' AND json_extract(configuration_json,'$.writer_version')=1
          AND json_extract(configuration_json,'$.legacy_run_id')=?
          AND json_extract(configuration_json,'$.archive_sha256')=?
        """, (legacy_run_id, sha256(archive_raw).hexdigest()),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("No unique database projection for this archive and legacy run")
    run_id, status, configuration = rows[0]
    return run_id, status, json.loads(configuration)


def compare_dsa_run(db, archive_directory, run_directory, *, model_run_id, stream_id, decode_id):
    """Check a current-format completed run and one archive-local review snapshot.

    The database projection and decode observation must already exist. The caller
    selects the run explicitly. The returned original evidence stays in memory.
    """
    archive_root = Path(archive_directory).resolve(strict=True)
    run_root = Path(run_directory).resolve(strict=True)
    if run_root.parent != archive_root / "runs":
        raise ValueError("DSA run must belong to the selected archive")
    archive_raw = _evidence_file(archive_root, "archive-manifest.json")
    run_raw = _evidence_file(run_root, "run-manifest.json")
    archive, run = _object(archive_raw), _object(run_raw)
    session = load_directed_review_session_from_archive(archive_root, run_root)
    if (
        run["status"] != "completed"
        or run["movie"] != archive["movie"]
        or run["scene"] != archive["scene"]
        or run["analysis"]["prompt_version"] != DIRECTED_PROMPT_VERSION
        or len(archive["scene"]["filters"]) != 1
    ):
        raise ValueError("DSA comparison requires a completed current-format single-filter run")
    stream, base, origin = _check_source(db, stream_id, decode_id, Path(session.movie_path), archive)
    source_id = stream["source_revision_id"]
    runs = _rows(
        db,
        """
        SELECT r.*, t.prompt, t.exclusions_json, target.name AS target_name
        FROM model_run r JOIN dsa_target_revision t USING(target_revision_id)
        JOIN dsa_request d USING(dsa_request_id)
        JOIN dsa_target target USING(target_id)
        WHERE r.model_run_id=? AND r.workflow_type='dsa' AND r.status='completed'
              AND d.status='completed' AND r.source_revision_id=?
    """,
        (model_run_id, source_id),
    )
    if not runs:
        raise ValueError("DSA comparison requires the selected completed database run and source")
    [selected] = runs
    target = archive["scene"]["filters"][0]
    config = _object(selected["configuration_json"].encode())
    writer = config.get("writer_version") == 1
    if writer:
        verify_original(db, model_run_id, "run", sha256(run_raw).hexdigest(), run_raw)
        pinned_run = latest_original(db, model_run_id, "run") == run_raw
    else:
        pinned_run = config["run_manifest_sha256"] == sha256(run_raw).hexdigest()
    if (
        selected["model_name"] != session.model_id
        or selected["prompt"] != target["instructions"]
        or json.loads(selected["exclusions_json"]) != target.get("exclusions", [])
        or config["legacy_run_id"] != session.run_id
        or config["archive_sha256"] != sha256(archive_raw).hexdigest()
        or not pinned_run
        or (writer and selected["target_name"] != target["category"])
        or config["prompt_version"] != DIRECTED_PROMPT_VERSION
    ):
        raise ValueError("DSA model run or target differs from the selected archive evidence")
    target_revision_id = selected["target_revision_id"]
    scope = dsa_scene_scope_id(source_id, stream_id, target_revision_id, archive_raw)
    if writer:
        if (config["review_scope_id"], config["stream_id"], config["decode_id"]) != (
            scope, stream_id, decode_id
        ):
            raise ValueError("DSA writer registration differs from the selected evidence")
        if archive["database_source_sha256"] != stream["full_sha256"]:
            raise ValueError("DSA acquisition source pin differs")
        verify_original(db, scope, "archive", "archive-manifest.json", archive_raw)
        scene_raw = _evidence_file(archive_root, "scene-specification.json")
        verify_original(db, scope, "scene", "scene-specification.json", scene_raw)
    covered, attempt_evidence = _compare_attempts(
        db,
        run,
        model_run_id,
        run_root,
        session,
        archive,
        stream_id,
        base,
        origin,
        source_id,
        writer,
    )
    members = [
        row[0]
        for row in db.execute(
            """
        SELECT frame_id FROM frame_set_member WHERE frame_set_id=? ORDER BY ordinal
    """,
            (selected["input_frame_set_id"],),
        )
    ]
    if covered != members:
        raise ValueError("DSA submission does not cover the exact ordered frame set")
    heads = _review_heads(db, scope, target_revision_id, set(members))

    decision_path = archive_root / "review/decisions.json"
    evidence = [("archive-manifest.json", archive_raw), ("run-manifest.json", run_raw)]
    decisions = {}
    review_raw = None
    if decision_path.exists() or decision_path.is_symlink():
        review_raw = _evidence_file(archive_root, "review/decisions.json")
        decisions = parse_archive_human_decisions(session, _object(review_raw))
        evidence.append(("review/decisions.json", review_raw))
    elif list((archive_root / "runs").glob("*/review/decisions.json")):
        raise ValueError("DSA run-local review requires independent qualification")

    if writer and latest_original(db, scope, "review") != review_raw:
        raise ValueError("DSA legacy review snapshot differs from the recorded event history")

    result = []
    for frame, frame_id in zip(session.frames, members, strict=True):
        row = heads.get(frame_id)
        decision = row["decision"] if row is not None else None
        legacy = decisions.get(frame.frame_key)
        actual = {"FLAG": "flagged", "CLEAR": "cleared"}.get(decision)
        if actual != (legacy.classification if legacy is not None else None):
            raise ValueError("DSA archive and database review decisions differ")
        result.append(
            DsaFrameParity(
                frame_id,
                frame.frame_key,
                frame.model_classification,
                row["human_assessment_id"] if row is not None else None,
                decision,
                effective_classification(frame, decisions),
            )
        )
    current_review = (
        _evidence_file(archive_root, "review/decisions.json") if decision_path.exists()
        or decision_path.is_symlink() else None
    )
    if current_review != review_raw:
        raise ValueError("DSA human review changed during comparison")
    if archive_raw != _evidence_file(
        archive_root, "archive-manifest.json"
    ) or run_raw != _evidence_file(run_root, "run-manifest.json"):
        raise ValueError("DSA manifests changed during comparison")
    return DsaRunParity(
        source_id,
        target_revision_id,
        scope,
        model_run_id,
        tuple(result),
        tuple(evidence + attempt_evidence),
    )
