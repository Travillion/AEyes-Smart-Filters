"""Observation-level SQLite backend for the existing Pass 1 review editor."""

import json
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.review import ReviewDataError, ReviewDecision, ReviewOutcome, _decision_to_dict
from aeyes.analysis.review_v3 import Pass1V3ReviewItem, Pass1V3ReviewSession

from .database import connect_database, read_snapshot
from .dsa_native import _now
from .dsa_native_review import ReviewConflict
from .frame_recovery import ReviewSourceVerifier, regenerate_frame_image
from .pass1_native import load_native_pass1_scan
from .pass1_v3 import _id, _json
from .source import _write_scope


class NativePass1Review:
    def __init__(self, database, project, scan):
        self.database = database
        self.project = project
        self.scan = scan
        self.verifier = ReviewSourceVerifier()

    @staticmethod
    @read_snapshot
    def _read(db, project, scan):
        status, config, plan, _ = load_native_pass1_scan(db, project, scan)
        rows = db.execute("""
            SELECT r.model_name, a.frame_id,a.normalization_json,
                   json_extract(r.configuration_json,'$.window_index') AS window_index,
                   t.name,t.taxonomy_revision_id,t.category_id, finding.raw_json
            FROM model_run r JOIN run_frame_coverage c USING(model_run_id)
            JOIN invocation_frame i USING(invocation_frame_id)
            JOIN frame_acquisition a USING(acquisition_id)
            LEFT JOIN model_assessment finding USING(invocation_frame_id)
            LEFT JOIN taxonomy_category t USING(category_id)
            WHERE r.project_id=? AND r.workflow_type='pass1' AND r.status='completed'
            AND json_extract(r.configuration_json,'$.legacy_run_key')=?
            ORDER BY window_index,a.actual_pts,t.name
        """, (project, scan)).fetchall()
        bounds = [w.analysis_range for w in plan.windows if w.selection_indices]
        location = db.execute("""
            SELECT path FROM source_media_location WHERE source_revision_id=? AND is_current=1
        """, (config["source_revision_id"],)).fetchone()
        items, bindings, heads, decisions = [], {}, {}, {}
        indexes, sequence, analyzed = set(), {}, []
        for row in rows:
            index = row["window_index"]
            indexes.add(index)
            frame = json.loads(row["normalization_json"])
            identity = (frame["pts"], frame["time_base_numerator"], frame["time_base_denominator"])
            timestamp = Decimal(frame["actual_timestamp"])
            if identity not in sequence:
                sequence[identity] = len(sequence)
                analyzed.append((timestamp, *identity))
            if row["name"] is None:
                continue
            observation = f"v3:{index}:{frame['frame_id']}:{row['name']}"
            scope = _id("review", scan, observation)
            head = db.execute("""
                SELECT human_assessment_id,decision,notes FROM human_assessment h
                WHERE frame_id=? AND review_scope_id=? AND NOT EXISTS
                    (SELECT 1 FROM human_assessment child
                     WHERE child.supersedes_assessment_id=h.human_assessment_id)
            """, (row["frame_id"], scope)).fetchone()
            bindings[observation] = (row["frame_id"], scope, row["taxonomy_revision_id"],
                                     row["category_id"])
            heads[observation] = head["human_assessment_id"] if head else None
            if head and head["decision"] != "WITHDRAW":
                decision = json.loads(head["notes"])
                decisions[observation] = ReviewDecision(
                    observation, ReviewOutcome(head["decision"]), decision["updated_at"],
                    decision["note"], decision["corrected_category"],
                )
            finding = json.loads(row["raw_json"])
            items.append(Pass1V3ReviewItem(
                observation, timestamp, finding["assessment"], row["name"], finding["reason"],
                row["model_name"], index, frame["source_frame_index"], sequence[identity],
                bounds[index].start, bounds[index].end, "", None, frame,
            ))
        path = location["path"] if location else ""
        return (Pass1V3ReviewSession(
            None, scan, status, path, Decimal(config["movie_duration_seconds"]),
            tuple(items), len(indexes), len(bounds), frozenset(indexes), tuple(analyzed),
        ), bindings, heads, decisions)

    def read(self):
        with closing(connect_database(self.database)) as db:
            session, _, heads, decisions = self._read(db, self.project, self.scan)
        return session, heads, decisions

    def image(self, observation):
        fields = observation.split(":")
        if len(fields) != 4 or fields[0] != "v3" or not fields[1].isdigit():
            raise ReviewDataError("Unknown Pass 1 observation")
        _, index, label, category = fields
        with closing(connect_database(self.database)) as db:
            row = db.execute("""
                SELECT i.acquisition_id FROM model_run r JOIN model_invocation m USING(model_run_id)
                JOIN invocation_frame i USING(invocation_id) JOIN frame_acquisition a USING(acquisition_id)
                JOIN model_assessment f USING(invocation_frame_id) JOIN taxonomy_category t USING(category_id)
                WHERE r.project_id=? AND r.workflow_type='pass1' AND r.status='completed'
                AND json_extract(r.configuration_json,'$.legacy_run_key')=?
                AND json_extract(r.configuration_json,'$.window_index')=?
                AND json_extract(a.normalization_json,'$.frame_id')=? AND t.name=?
            """, (self.project, self.scan, int(index), label, category)).fetchone()
            if row is None:
                raise ReviewDataError("Unknown Pass 1 observation")
            return regenerate_frame_image(db, row["acquisition_id"], review_source=self.verifier)

    def save(self, observation, expected_head, outcome=None, note="", corrected_category=None):
        if not isinstance(note, str):
            raise ReviewDataError("Review note must be text")
        with closing(connect_database(self.database)) as db, _write_scope(db):
            _, bindings, heads, decisions = self._read(db, self.project, self.scan)
            if observation not in bindings:
                raise ReviewDataError("Unknown Pass 1 observation")
            head = heads[observation]
            if expected_head is None or expected_head != (head or ""):
                raise ReviewConflict("Pass 1 review changed. Refresh before saving this observation.")
            if outcome is None and observation not in decisions:
                return None
            frame, scope, taxonomy, category = bindings[observation]
            decision = (ReviewDecision(observation, outcome, _now(), note, corrected_category)
                        if outcome is not None else None)
            wanted = (outcome.value, _json(_decision_to_dict(decision))) if decision else ("WITHDRAW", None)
            if head is None:
                db.execute("""
                    INSERT INTO review_scope(review_scope_id,scope_type,taxonomy_revision_id,category_id,definition_hash)
                    VALUES (?,'taxonomy',?,?,?)
                """, (scope, taxonomy, category, scope.split(":", 1)[1]))
            db.execute("""
                INSERT INTO human_assessment(human_assessment_id,frame_id,review_scope_id,
                                             decision,notes,supersedes_assessment_id)
                VALUES (?,?,?,?,?,?)
            """, (_id("review-event", scope, head, wanted), frame, scope, *wanted, head))
            return decision

    @staticmethod
    def media_available(session):
        return bool(session.movie_path and Path(session.movie_path).is_file())
