import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from fractions import Fraction
from hashlib import sha256

import pytest

from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
from aeyes.analysis.directed_review import (
    clear_human_classification,
    load_directed_review_session_from_archive,
    load_human_decisions,
    save_human_classification,
)
from aeyes.analysis.directed_scene import (
    prepare_directed_scene_archive,
    run_directed_scene_assessment,
)
from aeyes.analysis.pass2_handoff import Pass2Error, load_pass2_input
from aeyes.project.creation import create_project_database
from aeyes.project.database import connect_database
from aeyes.project.dsa_parity import compare_dsa_run, dsa_review_conflicts, dsa_scene_scope_id
from aeyes.project.pass2_evidence import (
    _read_decode,
    _store_decode,
    install_pass2_editorial_schema,
    observe_pass2_decode,
)
from aeyes.project.semantics import frame_set_hash


def _project_run(db, project, stream, archive_path, run_directory):
    """Build the disposable comparison projection with guarded project tables."""
    archive_raw = archive_path.read_bytes()
    archive = json.loads(archive_raw)
    run_raw = (run_directory / "run-manifest.json").read_bytes()
    run = json.loads(run_raw)
    run_id = run["run_id"]
    source = project.source_revision_id
    owner = project.project_id
    frame_set = f"{run_id}-input"
    db.execute(
        """
        INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose)
        VALUES (?,?,?,'dsa_input')
    """,
        (frame_set, owner, source),
    )
    frames = {}
    members = []
    for ordinal, frame in enumerate(archive["frames"]):
        pts = frame["pts"]
        frame_id = f"pts-{pts}"
        acquisition = f"{run_id}-{ordinal}"
        image = (archive_path.parent / frame["image_path"]).read_bytes()
        db.execute(
            "INSERT INTO canonical_frame VALUES (?,?,?,?,?) ON CONFLICT(frame_id) DO NOTHING",
            (frame_id, owner, source, stream, pts),
        )
        db.execute(
            """
            INSERT INTO artifact(
                artifact_id,project_id,source_revision_id,role,relative_path,byte_length,sha256
            ) VALUES (?,?,?,'dsa_frame',?,?,?)
        """,
            (
                acquisition,
                owner,
                source,
                f"scratch/{acquisition}.jpg",
                len(image),
                sha256(image).hexdigest(),
            ),
        )
        requested = Fraction(frame["requested_timestamp"])
        db.execute(
            """
            INSERT INTO frame_acquisition(
                acquisition_id,frame_id,source_revision_id,requested_time_num,requested_time_den,
                actual_pts,decoder,status,artifact_id
            ) VALUES (?,?,?,?,?,?,'software','acquired',?)
        """,
            (
                acquisition,
                frame_id,
                source,
                requested.numerator,
                requested.denominator,
                pts,
                acquisition,
            ),
        )
        db.execute("INSERT INTO frame_set_member VALUES (?,?,?)", (frame_set, ordinal, frame_id))
        frames[frame["frame_id"]] = frame_id, acquisition
        members.append({"ordinal": ordinal, "stream_id": stream, "pts": pts})
    db.execute(
        """
        UPDATE frame_set SET status='sealed', member_count=?, semantic_hash=? WHERE frame_set_id=?
    """,
        (len(members), frame_set_hash(owner, source, "dsa_input", members), frame_set),
    )
    db.execute(
        """
        INSERT INTO dsa_request(
            dsa_request_id,project_id,source_revision_id,target_revision_id,input_frame_set_id
        ) VALUES (?,?,?,'target-r1',?)
    """,
        (run_id, owner, source, frame_set),
    )
    db.execute(
        """
        INSERT INTO model_run(
            model_run_id,project_id,source_revision_id,workflow_type,input_frame_set_id,
            dsa_request_id,target_revision_id,model_name,configuration_json
        ) VALUES (?,?,?,'dsa',?,?,'target-r1',?,?)
    """,
        (
            run_id,
            owner,
            source,
            frame_set,
            run_id,
            run["analysis"]["model_id"],
            json.dumps(
                {
                    "legacy_run_id": run_id,
                    "archive_sha256": sha256(archive_raw).hexdigest(),
                    "run_manifest_sha256": sha256(run_raw).hexdigest(),
                    "prompt_version": run["analysis"]["prompt_version"],
                }
            ),
        ),
    )
    db.execute("UPDATE model_run SET status='running' WHERE model_run_id=?", (run_id,))
    attempt_ordinal = 0
    for batch in run["batch_results"]:
        for summary in batch["attempts"]:
            attempt_ordinal += 1
            invocation = f"{run_id}-attempt-{attempt_ordinal}"
            raw = (run_directory / summary["artifact"]).read_bytes()
            record = json.loads(raw)
            db.execute(
                """
                INSERT INTO model_invocation(
                    invocation_id,model_run_id,attempt_number,status,request_json
                ) VALUES (?,?,?,'submitted',?)
            """,
                (
                    invocation,
                    run_id,
                    attempt_ordinal,
                    json.dumps(
                        {
                            **{
                                key: record[key]
                                for key in ("batch_index", "session_number", "attempt_number")
                            },
                            "legacy_artifact_sha256": sha256(raw).hexdigest(),
                        }
                    ),
                ),
            )
            content = record["raw_response_content"]
            if summary["status"] == "failed":
                db.execute(
                    """
                    UPDATE model_invocation SET status='invalid',response_text=?,error_text=?
                    WHERE invocation_id=?
                """,
                    (content, record["error"], invocation),
                )
                continue
            projection = json.loads(content)
            coverage = []
            for item in projection["frame_assessments"]:
                frame_id, acquisition = frames[item["frame_id"]]
                item["frame_id"] = frame_id
                slot = f"{invocation}-{frame_id}"
                db.execute(
                    "INSERT INTO invocation_frame VALUES (?,?,?,?,'assessed')",
                    (slot, invocation, frame_id, acquisition),
                )
                db.execute(
                    """
                    INSERT INTO model_assessment(
                        assessment_id,invocation_frame_id,assessment_type,visible
                    ) VALUES (?,?,'dsa',?)
                """,
                    (slot, slot, item["visible"]),
                )
                coverage.append((slot, run_id, frame_id, slot))
            db.execute(
                """
                UPDATE model_invocation SET status='completed',response_text=? WHERE invocation_id=?
            """,
                (json.dumps(projection), invocation),
            )
            db.executemany("INSERT INTO run_frame_coverage VALUES (?,?,?,?,'completed')", coverage)
    db.execute(
        """
        UPDATE model_run SET status='completed',completed_at='fixture' WHERE model_run_id=?
    """,
        (run_id,),
    )
    return run_id


def _event(db, scope, event, decision, prior=None):
    db.execute(
        """
        INSERT INTO human_assessment(
            human_assessment_id,frame_id,review_scope_id,decision,supersedes_assessment_id,created_at
        ) VALUES (?,'pts-500',?,?,?,'same-time')
    """,
        (event, scope, decision, prior),
    )


@pytest.fixture
def scenes(tmp_path, monkeypatch):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    movie = tmp_path / "generated.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=4",
            "-frames:v",
            "8",
            "-c:v",
            "ffv1",
            str(movie),
        ],
        check=True,
        timeout=60,
    )

    class LocalStub:
        def __init__(self, *, model, **_kwargs):
            self.visible = model == "flag-model"
            self.first = True

        def check_available(self):
            pass

        def _request_json(self, _method, _path, request):
            lines = request["messages"][1]["content"].splitlines()
            ids = [
                line.split(";", 1)[0].split("=")[1]
                for line in lines
                if line.startswith("- frame_id=")
            ]
            assert len(request["messages"][1]["images"]) == len(ids)
            if self.first:
                self.first = False
                return {"message": {"content": '  {"frame_assessments":[\n'}}
            assessments = [
                {"frame_id": label, "visible": self.visible, "reason": "Fixture result"}
                for label in ids
            ]
            return {
                "message": {
                    "content": "  "
                    + json.dumps(
                        {
                            "frame_assessments": assessments,
                        }
                    )
                    + "\n"
                }
            }

    monkeypatch.setattr("aeyes.analysis.directed_scene.LocalOllamaAnalyzer", LocalStub)
    project_path = tmp_path / "scratch.aeyes"
    project = create_project_database(project_path, movie, include_full_sha256=True)
    spec = tmp_path / "scene.json"
    target = {"category": "test", "instructions": "Qualify the specified image.", "exclusions": []}
    with closing(connect_database(project_path)) as db:
        stream = db.execute("SELECT stream_id FROM video_stream").fetchone()[0]
        install_pass2_editorial_schema(db)
        decode = observe_pass2_decode(db, stream, movie)
        db.execute("INSERT INTO dsa_target VALUES ('target',?,'test')", (project.project_id,))
        db.execute(
            """
            INSERT INTO dsa_target_revision(target_revision_id,target_id,revision_number,prompt)
            VALUES ('target-r1','target',1,?)
        """,
            (target["instructions"],),
        )
        entries = []
        for scene, start, models in (
            ("left", "0", ("flag-model", "clear-model")),
            ("right", "0.5", ("flag-model",)),
        ):
            spec.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0.0",
                        "scene": {
                            "id": scene,
                            "title": scene,
                            "description": "Generated test scene.",
                            "start_seconds": start,
                            "end_seconds": "1",
                            "filters": [target],
                        },
                    }
                ),
                encoding="utf-8",
            )
            root = tmp_path / scene
            archive = prepare_directed_scene_archive(movie, spec, root, fps=2, decoder="software")
            scope = dsa_scene_scope_id(
                project.source_revision_id, stream, "target-r1", archive.read_bytes()
            )
            db.execute(
                """
                INSERT INTO review_scope(review_scope_id,scope_type,target_revision_id,definition_hash)
                VALUES (?,'dsa_target','target-r1',?)
            """,
                (scope, scope.removeprefix("dsa-scene-v1:")),
            )
            for model in models:
                run = root / "runs" / model
                run_directed_scene_assessment(archive, run, model=model, batch_size=1)
                run = run.rename(
                    run.with_name(json.loads((run / "run-manifest.json").read_bytes())["run_id"])
                )
                run_id = _project_run(db, project, stream, archive, run)
                session = load_directed_review_session_from_archive(root, run)
                entries.append((root, run, run_id, scope, session))
        db.commit()
        yield project_path, db, stream, decode, entries


def test_opt_in_read_only_parity_and_review_history(scenes):
    project, db, stream, decode, (first, rerun, overlapping) = scenes
    left_session, right_session = first[-1], overlapping[-1]
    left_key = left_session.frames[-1].frame_key
    right_key = right_session.frames[-1].frame_key
    save_human_classification(left_session, left_key, "cleared")
    save_human_classification(right_session, right_key, "flagged")
    with db:
        _event(db, first[3], "left-clear", "CLEAR")
        _event(db, overlapping[3], "right-flag", "FLAG")

    def compare(reader, entry):
        root, run, run_id, _, _ = entry
        return compare_dsa_run(
            reader,
            root,
            run,
            model_run_id=run_id,
            stream_id=stream,
            decode_id=decode,
        )

    files = [
        project,
        *(
            file
            for root in (first[0], overlapping[0])
            for file in root.rglob("*")
            if file.is_file()
        ),
    ]
    snapshot = {path: path.read_bytes() for path in files}
    with closing(sqlite3.connect(project.as_uri() + "?mode=ro", uri=True)) as reader:
        left, later, right = (compare(reader, entry) for entry in (first, rerun, overlapping))
        assert all(path.read_bytes() == original for path, original in snapshot.items())
        assert not reader.in_transaction
    left_frame, later_frame = left.frames[-1], later.frames[-1]
    assert (left_frame.model_classification, later_frame.model_classification) == (
        "flagged",
        "cleared",
    )
    assert left_frame.effective_classification == later_frame.effective_classification == "cleared"
    assert left_frame.review_event_id == later_frame.review_event_id == "left-clear"
    assert right.frames[-1].frame_id == left_frame.frame_id
    assert dsa_review_conflicts([right, left, later]) == {
        ("target-r1", "pts-500"): tuple(sorted((left.review_scope_id, right.review_scope_id)))
    }
    assert left.evidence[2][0] == "review/decisions.json"
    assert left.evidence[2][1] == snapshot[first[0] / "review/decisions.json"]
    assert (
        json.loads(dict(left.evidence)["responses/batch-0001-attempt-0001.json"])[
            "raw_response_content"
        ]
        == '  {"frame_assessments":[\n'
    )

    draft = build_block_draft(left_session, load_human_decisions(left_session))
    revision = save_block_draft(left_session, draft)
    revision_bytes = revision.read_bytes()
    assert load_pass2_input(first[0], 1).draft.cut_frame_keys == draft.cut_frame_keys
    save_human_classification(left_session, left_key, "flagged")
    with db:
        _event(db, first[3], "left-corrected", "FLAG", "left-clear")
    corrected = compare(db, first).frames[-1]
    assert corrected.review_decision == "FLAG"
    assert dsa_review_conflicts([compare(db, first), compare(db, overlapping)]) == {}
    with pytest.raises(Pass2Error, match="Content decisions changed"):
        load_pass2_input(first[0], 1)

    clear_human_classification(left_session, left_key)
    with db:
        _event(db, first[3], "left-withdrawn", "WITHDRAW", "left-corrected")
    current, other = (compare(db, entry).frames[-1] for entry in (first, rerun))
    assert current.review_decision == other.review_decision == "WITHDRAW"
    assert current.effective_classification == "flagged"
    assert other.effective_classification == "cleared"
    assert revision.read_bytes() == revision_bytes
    assert [
        tuple(row)
        for row in db.execute(
            """
        SELECT human_assessment_id, decision, supersedes_assessment_id
        FROM human_assessment WHERE review_scope_id=? ORDER BY human_assessment_id
    """,
            (first[3],),
        )
    ] == [
        ("left-clear", "CLEAR", None),
        ("left-corrected", "FLAG", "left-clear"),
        ("left-withdrawn", "WITHDRAW", "left-corrected"),
    ]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute(
            "UPDATE human_assessment SET decision='FLAG' WHERE human_assessment_id='left-clear'"
        )
    db.rollback()
    with pytest.raises(sqlite3.IntegrityError):
        _event(db, overlapping[3], "cross-scene", "CLEAR", "left-withdrawn")
    db.rollback()
    _event(db, first[3], "invalid-withdrawal", "WITHDRAW", "left-withdrawn")
    with pytest.raises(ValueError, match="predecessor"):
        compare(db, first)
    db.rollback()


def test_changed_attempt_bytes_and_legacy_fallback_are_rejected(scenes):
    _, db, stream, decode, (first, _, _) = scenes
    root, run, run_id, _, _ = first
    attempt = run / "responses/batch-0001-attempt-0002.json"
    raw = attempt.read_bytes()
    attempt.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="artifact or submission differs"):
        compare_dsa_run(db, root, run, model_run_id=run_id, stream_id=stream, decode_id=decode)
    attempt.write_bytes(raw)
    legacy = run / "review/decisions.json"
    legacy.parent.mkdir()
    legacy.write_bytes(b"{}")
    with pytest.raises(ValueError, match="run-local review"):
        compare_dsa_run(db, root, run, model_run_id=run_id, stream_id=stream, decode_id=decode)
    assert legacy.read_bytes() == b"{}"
    assert not (root / "review").exists()


def test_new_decode_ambiguity_blocks_previously_comparable_frame(scenes):
    _, db, stream, decode, (first, _, _) = scenes
    root, run, run_id, _, _ = first
    _, evidence = _read_decode(db, decode)
    evidence["pts"] = sorted([*evidence["pts"], 500])
    _store_decode(db, stream, evidence)
    with pytest.raises(ValueError, match="ambiguous"):
        compare_dsa_run(db, root, run, model_run_id=run_id, stream_id=stream, decode_id=decode)
